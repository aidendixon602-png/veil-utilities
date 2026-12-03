"""Logging: which channel gets what, the compact embeds, the ,logs panel and commands, and the ban-log button."""
from __future__ import annotations

import asyncio
import logging as pylogging
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands, tasks

import cogs.logging as L
from cogs.logging import OFF, BanLogButton, ChannelPick, KindSelect, LogPanel, Logging, canon, describe
from core import logembeds as fmt
from core.bot import EXTENSIONS, Veil
from core.utils import Colors, Ignored, UserError


@pytest.fixture(autouse=True)
def no_audit_wait(monkeypatch):
    monkeypatch.setattr(fmt, "AUDIT_SETTLE", 0)
    monkeypatch.setattr(L, "FEED_WAIT", 0)  # feed lines go out straight away in tests


def test_feed_lines_arriving_together_share_one_message_until_it_is_full(monkeypatch):
    async def go():
        channel = text_channel(1, "command-logs")
        posted = SimpleNamespace(edit=AsyncMock())
        channel.send.return_value = posted
        cog, _ = make_cog()
        await asyncio.gather(*(cog.post_line(channel, f"line {i}") for i in range(3)))
        assert channel.send.await_count == 1 and posted.edit.await_args.kwargs["content"] == "line 0\nline 1\nline 2"
        monkeypatch.setattr(L, "FEED_LIMIT", 20)  # no room left: a new message starts
        await cog.post_line(channel, "line 3 is too long to fit")
        assert channel.send.await_count == 2
    asyncio.run(go())


# ------------------------------------------------------------------ tiny stand-ins for Discord objects

class Obj(SimpleNamespace):
    """Hashable (usable as a dict key, like Discord's own objects) and prints as its name."""
    __hash__ = object.__hash__

    def __str__(self):
        return getattr(self, "name", "obj")


def text_channel(cid: int, name: str, *, can_send: bool = True):
    ch = MagicMock(spec=discord.TextChannel)  # a spec'd mock really is a TextChannel as far as isinstance goes
    ch.id, ch.name, ch.mention = cid, name, f"<#{cid}>"
    ch.send, ch.delete, ch.edit = AsyncMock(), AsyncMock(), AsyncMock()
    ch.category_id, ch.topic = None, None
    ch.permissions_for.return_value = SimpleNamespace(view_channel=can_send, send_messages=can_send, embed_links=can_send)
    return ch


def make_guild(channels=(), *, manage_channels=True, view_audit_log=False, gid=10):
    chans = {c.id: c for c in channels}
    me = Obj(id=2, guild_permissions=SimpleNamespace(manage_channels=manage_channels, view_audit_log=view_audit_log))
    guild = SimpleNamespace(id=gid, me=me, default_role=Obj(id=1), text_channels=list(channels),
                            categories=[], icon=None, owner_id=100, member_count=50,
                            get_channel=lambda cid: chans.get(cid), get_member=lambda uid: None)
    for c in channels:
        c.guild = guild
    return guild


def make_cog(cfg=None):
    store = {"logs": dict(cfg or {})}
    extra_guilds: dict[tuple[int, str], dict] = {}
    primary_gid: list[int] = []

    async def get_config(gid, module, default=None):
        if gid == 0 or module == "global":
            return store.setdefault(module, {})
        if not primary_gid:
            primary_gid.append(gid)
        if gid == primary_gid[0]:
            return store.setdefault(module, {})
        return extra_guilds.setdefault((gid, module), {})

    async def set_config(gid, module, data):
        if gid == 0 or module == "global":
            store[module] = data
            return
        if not primary_gid:
            primary_gid.append(gid)
        if gid == primary_gid[0]:
            store[module] = data
        else:
            extra_guilds[(gid, module)] = data

    bot = SimpleNamespace(db=SimpleNamespace(get_config=AsyncMock(side_effect=get_config),
                                             set_config=AsyncMock(side_effect=set_config)),
                          add_dynamic_items=MagicMock(), remove_dynamic_items=MagicMock(),
                          is_owner=AsyncMock(return_value=False))
    return Logging(bot), store


def member(uid=7, name="ham", display=None, *, roles=(), bot=False, created_days=400):
    return Obj(
        id=uid, name=name, display_name=display or name, mention=f"<@{uid}>", bot=bot,
        display_avatar=SimpleNamespace(url="https://cdn.example/a.png"), roles=list(roles),
        created_at=discord.utils.utcnow() - timedelta(days=created_days), joined_at=discord.utils.utcnow() - timedelta(days=3),
        guild=SimpleNamespace(id=10, member_count=50, icon=None), nick=None, timed_out_until=None)


def role(rid, name="Mod", color=0, default=False):
    return SimpleNamespace(id=rid, name=name, mention=f"<@&{rid}>", color=discord.Colour(color), is_default=lambda: default,
                           guild=SimpleNamespace(icon=None), hoist=False, mentionable=False,
                           permissions=discord.Permissions.none())


def message(*, content="hello", author=None, channel=None, attachments=(), mid=500):
    author = author or member()
    channel = channel or SimpleNamespace(id=30, mention="<#30>", name="general")
    return SimpleNamespace(id=mid, content=content, author=author, channel=channel, attachments=list(attachments),
                           guild=SimpleNamespace(id=10), jump_url="https://discord.com/channels/10/30/500",
                           created_at=discord.utils.utcnow())


# ------------------------------------------------------------------ names and which channel is used

def test_category_names_and_aliases_resolve():
    assert canon("Moderation") == canon("mod") == canon("bans") == "bans"
    assert canon("Joins & leaves") == canon("joins") == "joinleave"
    assert canon("VC") == "voice" and canon("Messages") == "messages"
    assert canon("nonsense") is None
    assert set(L.TYPES) == set(L.KINDS)


def test_explicit_channel_wins_then_recognisable_names_then_server_log():
    msg, auto_roles, srv = text_channel(1, "my-messages"), text_channel(2, "role-logs"), text_channel(3, "server-logs")
    guild = make_guild([msg, auto_roles, srv])
    cfg = {"messages": 1}
    assert L._channel_for(guild, cfg, "messages") is msg            # set in the config
    assert L._channel_for(guild, cfg, "roles") is auto_roles        # found by name
    assert L._channel_for(guild, cfg, "voice") is srv               # no voice channel: general server log
    assert L._channel_for(guild, cfg, "commands") is None           # commands never spill into the server log
    assert L._channel_for(guild, cfg, "bans") is None


def test_off_means_off_even_when_a_channel_with_a_matching_name_exists():
    guild = make_guild([text_channel(1, "message-logs")])
    assert L._channel_for(guild, {"messages": OFF}, "messages") is None
    assert describe(guild, {"messages": OFF}, "messages") == "`off`"


def test_joins_and_leaves_have_their_own_channel_and_fall_back_to_the_one_they_share():
    """One member stream: joins, leaves and nicknames share a channel. A server set up under an older name (joins
    in #member-logs, leaves in #join-logs) still logs both halves instead of dropping one."""
    members, joins = text_channel(1, "x"), text_channel(2, "y")
    guild = make_guild([members, joins])
    assert L._channel_for(guild, {"members": 1}, "joinleave") is members      # the channel the two share
    assert L._channel_for(guild, {"members": 1, "joinleave": 2}, "joinleave") is joins
    assert L._channel_for(guild, {"members": OFF}, "joinleave") is None
    assert L._channel_for(guild, {"joinleave": OFF}, "joinleave") is None     # off is off, even for the shared one
    assert L._channel_for(make_guild([text_channel(3, "join-logs")]), {}, "joinleave").name == "join-logs"
    both = make_guild([text_channel(4, "member-logs"), text_channel(5, "join-logs")])
    assert L._channel_for(both, {}, "joinleave").name == "join-logs"          # its own name comes first
    assert L._channel_for(both, {}, "members").name == "member-logs"


def test_a_general_log_named_after_another_bot_still_takes_every_category():
    """The screenshot's server: nothing configured, one `#veil-utilities-logging`. A general log must take
    every category instead of dropping nine of them on the floor."""
    guild = make_guild([text_channel(1, "veil-utilities-logging"), text_channel(2, "join-logs"),
                        text_channel(3, "command-logs")])
    for kind in ("server", "antinuke", "messages", "roles", "channels", "voice"):
        assert L._channel_for(guild, {}, kind).name == "veil-utilities-logging"
    assert L._channel_for(guild, {}, "joinleave").name == "join-logs"
    assert L._channel_for(guild, {}, "commands").name == "command-logs"
    assert L._channel_for(guild, {}, "bans") is None          # never spills into the general log
    assert L._channel_for(guild, {"server": OFF}, "messages") is None   # off stays off


def test_legacy_channel_names_still_work():
    guild = make_guild([text_channel(1, "ban-logs"), text_channel(2, "veil-utilities-logging"), text_channel(3, "command-logs")])
    assert L._channel_for(guild, {}, "bans").name == "ban-logs"
    assert L._channel_for(guild, {}, "commands").name == "command-logs"
    assert L._channel_for(guild, {}, "server").name == "veil-utilities-logging"
    assert L._channel_for(guild, {}, "antinuke").name == "veil-utilities-logging"


def test_describe_reads_naturally_for_the_panel():
    guild = make_guild([text_channel(1, "message-logs"), text_channel(2, "elsewhere")])
    assert describe(guild, {"roles": 2}, "roles") == "<#2>"
    assert describe(guild, {}, "messages") == "<#1> *(auto)*"
    assert describe(guild, {}, "voice") == "`not set`"


def test_the_panel_names_the_channel_a_category_actually_rides_in():
    """`,logs` used to say "not set" for timeouts while the bot filed them in `#mod-logs`: that reads as "you are
    losing your timeouts". A category with no setting of its own names where it really lands."""
    guild = make_guild([text_channel(1, "mod-logs"), text_channel(2, "join-logs")])
    assert describe(guild, {}, "timeouts") == "<#1> *(shared)*"          # the moderation log, as posted
    only_bans = make_guild([text_channel(1, "bans"), text_channel(2, "join-logs")])
    assert describe(only_bans, {}, "timeouts") == "<#2> *(shared)*"      # #bans gets bans only: the join log
    assert describe(only_bans, {}, "bans") == "`not set`"   # a channel called #bans is picked up by setting only
    assert describe(make_guild([]), {}, "timeouts") == "`not set`"


def test_route_skips_ignored_channels_and_members_and_tries_fallbacks_in_order():
    async def go():
        mods, members = text_channel(1, "a"), text_channel(2, "b")
        guild = make_guild([mods, members])
        cog, _ = make_cog({"bans": 1, "members": 2, "messages": 2, "ignore": {"channels": [99], "users": [55]}})
        assert await cog.route(guild, "messages") is members
        assert await cog.route(guild, "messages", channel_id=99) is None
        assert await cog.route(guild, "messages", user_id=55) is None
        assert await cog.route(guild, "bans", "members") is mods
        cog2, _ = make_cog({"bans": OFF, "members": 2})
        assert await cog2.route(guild, "bans", "members") is members
        assert await cog.route(None if False else guild, "voice") is None
    asyncio.run(go())


# ------------------------------------------------------------------ creating the channels

def creating_guild(existing=(), **kw):
    created = []

    async def create_text_channel(name, **kwargs):
        ch = text_channel(100 + len(created), name)
        created.append((ch, kwargs))
        guild.text_channels.append(ch)
        guild.get_channel = lambda cid, _old=guild.get_channel: next((c for c, _ in created if c.id == cid), None) or _old(cid)
        return ch

    async def create_category(name, **kwargs):
        cat = SimpleNamespace(id=99, name=name)
        guild.categories.append(cat)
        return cat

    guild = make_guild(existing, **kw)
    guild.create_text_channel, guild.create_category = create_text_channel, create_category
    return guild, created


def test_setup_creates_one_private_channel_per_category_and_points_the_config_at_them():
    async def go():
        guild, created = creating_guild()
        cog, store = make_cog()
        made = await cog.ensure_default_channels(guild)
        names = {c.name for c in made}
        assert names == {"join-logs", "command-logs", "veil-utilities-logging", "antinuke-logs", "role-logs",
                         "channel-logs", "voice-logs", "mod-logs"}
        overwrites = created[0][1]["overwrites"]
        assert overwrites[guild.default_role].view_channel is False
        assert all(kwargs["category"].name == "VEIL LOGS" for _, kwargs in created)
        by_name = {c.name: c.id for c in made}
        assert store["logs"]["bans"] == by_name["mod-logs"] and store["logs"]["roles"] == by_name["role-logs"]
        assert store["logs"]["joinleave"] == by_name["join-logs"]
        assert store["logs"]["channels"] == by_name["channel-logs"] and store["logs"]["voice"] == by_name["voice-logs"]
        assert {store["logs"][k] for k in ("messages", "server")} == {
            by_name["veil-utilities-logging"]}  # no channel of their own: they share the general log
    asyncio.run(go())


def test_setup_reuses_existing_channels_and_respects_off_and_existing_settings():
    async def go():
        existing = text_channel(1, "role-logs")
        chosen = text_channel(2, "my-roles")
        guild, created = creating_guild([existing, chosen])
        cog, store = make_cog({"roles": 2, "voice": OFF})
        made = await cog.ensure_default_channels(guild)
        names = {c.name for c in made}
        assert "role-logs" not in names and "voice-logs" not in names   # reused by name, and off stays off
        assert store["logs"]["roles"] == 2 and store["logs"]["voice"] == OFF
    asyncio.run(go())


def test_setup_needs_manage_channels_and_does_nothing_when_all_set():
    async def go():
        cog, _ = make_cog()
        guild, _ = creating_guild(manage_channels=False)
        assert await cog.ensure_default_channels(guild) == []
        ids = {k: i for i, k in enumerate(L.SETUP_KINDS, start=1)}
        done = [text_channel(i, f"c{i}") for i in ids.values()]
        cog2, _ = make_cog(ids)
        assert await cog2.ensure_default_channels(make_guild(done)) == []
    asyncio.run(go())


# ------------------------------------------------------------------ the cards (A + B) and the feed lines (C)

def body(e: discord.Embed) -> list[str]:
    return [line for line in (e.description or "").splitlines() if line]


def detail(e: discord.Embed, label: str) -> str | None:
    """The value of a `**Label:** value` line on a card."""
    prefix = f"**{label}:** "
    return next((line[len(prefix):] for line in body(e) if line.startswith(prefix)),
                next((f.value for f in e.fields if f.name == label), None))


def test_deleted_message_has_clear_compact_card_and_details():
    deleted = fmt.message_deleted(message(content="line one\nline two", attachments=[
        SimpleNamespace(filename="cat.png", url="https://cdn/cat.png")]))
    fields = {field.name: field.value for field in deleted.fields}
    assert deleted.color.value == Colors.error
    assert deleted.title == "Message Deleted"
    assert deleted.author.name == "ham" and deleted.author.icon_url == "https://cdn.example/a.png"
    assert deleted.description is None
    assert fields["Author"] == "<@7>" and fields["Channel"] == "<#30>"
    assert fields["Content"] == "line one\nline two"
    assert fields["Attachments"] == "[cat.png](https://cdn/cat.png)" and fields["Sent"].startswith("<t:")
    assert deleted.footer.text == "User ID: 7 • Message ID: 500"
    assert deleted.timestamp is not None


def test_empty_details_are_left_out():
    card = fmt.entry_card(Colors.error, "x happened", details=[("Reason", ""), ("Who", None), ("Where", "here")])
    assert card.title == "Audit Entry" and card.description == "x happened"
    assert [(f.name, f.value) for f in card.fields] == [("Where", "here")]
    assert fmt.person(member(5, "bad")) == "<@5> (`bad`)" and fmt.person(None) == "Unknown"


def test_deleted_by_a_moderator_says_so_but_self_deletes_do_not():
    def fields(card):
        return {f.name: f.value for f in card.fields}
    assert fields(fmt.message_deleted(message(), actor=member(9, "mod")))["Deleted By"] == "<@9>"
    assert "Deleted By" not in fields(fmt.message_deleted(message(), actor=message().author))
    assert "Deleted By" not in fields(fmt.message_deleted(message()))


def test_edit_card_shows_before_after_jump_and_ids():
    card = fmt.message_edited(message(content="old text"), message(content="new text"))
    fields = {f.name: f.value for f in card.fields}
    assert card.title == "Message Edited" and card.color.value == fmt.SLATE
    assert fields["Before"] == "old text" and fields["After"] == "new text"
    assert "[Jump](https://discord.com/channels/10/30/500)" in fields["Channel"]
    assert card.footer.text == "User ID: 7 • Message ID: 500"
    long = fmt.message_edited(message(content="x" * 5000), message(content="y\n" * 3000))
    assert all(len(f.value) <= 1024 for f in long.fields)


def test_long_content_is_cut_to_fit_discords_limits():
    big = fmt.message_deleted(message(content="z" * 9000))
    assert all(len(f.value) <= 1024 for f in big.fields)
    assert len(big) <= 6000


def test_lists_are_cut_with_a_count_instead_of_overflowing():
    lines = [f"• line number {i} with some padding to make it long enough" for i in range(60)]
    out = fmt.bullets(lines)
    assert len(out) <= 1024 and out.splitlines()[-1].startswith("+") and out.endswith("more")
    assert fmt.bullets(["a", "b"]) == "a\nb"


def test_join_flags_brand_new_accounts_and_shows_the_member_number():
    fresh = fmt.member_joined(member(created_days=2))
    old = fmt.member_joined(member(created_days=900))
    assert detail(fresh, "Flag").startswith("New account (") and detail(old, "Flag") is None
    assert old.title == "Member Joined" and detail(old, "Member") == "<@7>" and detail(old, "Member Count") == "#50"
    assert old.footer.text == "User ID: 7" and old.color.value == Colors.success and old.author.name == "ham"
    assert fmt.member_joined(member(bot=True)).title == "Bot Added"


def test_leave_and_kick_are_different_cards():
    m = member(roles=[role(1, "everyone", default=True), role(2, "Mod"), role(3, "VIP")])
    left = fmt.member_left(m)
    assert left.color.value == Colors.error and left.title == "Member Left"
    assert detail(left, "Roles (2)") == "<@&3> <@&2>" and detail(left, "Joined").startswith("<t:")
    assert detail(left, "Members") == "50"
    kicked = fmt.member_left(m, member(9, "mod"), "spam")
    assert kicked.color.value == Colors.warn and kicked.title == "Member Kicked"
    assert detail(kicked, "Moderator") == "<@9>" and detail(kicked, "Reason") == "spam"
    assert detail(kicked, "Members") is None


def test_ban_and_unban_cards_name_the_moderator_and_the_reason():
    user = member(5, "bad")
    banned = fmt.user_banned(user, member(9, "mod"), "raid")
    assert banned.author.name == "bad" and banned.color.value == Colors.error and banned.title == "Member Banned"
    assert detail(banned, "Target") == "<@5>" and detail(banned, "Moderator") == "<@9>"
    assert detail(banned, "Reason") == "raid"
    unknown = fmt.user_banned(user)
    assert detail(unknown, "Moderator") == "Unknown" and detail(unknown, "Reason") == "None"
    clicked = fmt.user_unbanned(user, member(9, "mod"), clicked=True)
    assert clicked.color.value == Colors.success and clicked.title == "Member Unbanned"
    assert detail(clicked, "Reason") == "Log button"


def test_nickname_card_shows_both_names_and_who_changed_it():
    e = fmt.nickname_changed(member(), "old", None, member(9, "mod"))
    assert e.title == "Nickname Changed" and e.color.value == fmt.SLATE
    assert detail(e, "Changed By") == "<@9>" and detail(e, "Nickname") == "`old` → None"
    self_edit = fmt.nickname_changed(member(), None, "new", member())
    assert detail(self_edit, "Changed By") is None and detail(self_edit, "Nickname") == "None → `new`"


def test_role_change_cards_pick_a_colour_and_list_each_side():
    m, added, removed = member(), [role(2, "Mod")], [role(3, "VIP")]
    given = fmt.roles_changed(m, added, [])
    assert given.color.value == Colors.success and given.title == "Roles Updated"
    assert fmt.roles_changed(m, [], removed).color.value == Colors.error
    mixed = fmt.roles_changed(m, added, removed, member(9, "mod"), "cleanup")
    assert mixed.color.value == fmt.SLATE
    assert detail(mixed, "Changed By") == "<@9>" and detail(mixed, "Added (1)") == "<@&2>"
    assert detail(mixed, "Removed (1)") == "<@&3>" and detail(mixed, "Reason") == "cleanup"


def test_handing_out_a_dangerous_role_is_flagged():
    admin = role(2, "Boss")
    admin.permissions = discord.Permissions(administrator=True)
    mgr = role(3, "Mgr")
    mgr.permissions = discord.Permissions(manage_roles=True, kick_members=True)
    card = fmt.roles_changed(member(), [admin, mgr, role(4, "Plain")], [])
    assert detail(card, "Elevated Permissions") == "<@&2>: Administrator\n<@&3>: Manage Roles, Kick Members"
    assert fmt.dangerous(admin) == ["administrator"] and fmt.dangerous(role(9)) == []


def test_timeout_cards():
    until = discord.utils.utcnow() + timedelta(hours=1, minutes=5)
    e = fmt.timed_out(member(), until, member(9, "mod"), "calm down")
    assert e.title == "Member Timed Out" and detail(e, "Moderator") == "<@9>"
    assert "1 hour, 5 minutes" in detail(e, "Duration") and "<t:" in detail(e, "Duration")
    assert detail(e, "Reason") == "calm down"
    cleared = fmt.timeout_removed(member(), member(9, "mod"))
    assert cleared.title == "Timeout Removed" and detail(cleared, "Moderator") == "<@9>"


def test_role_diffs_only_list_what_changed():
    a, b = role(1, "Old"), role(1, "New", color=0xFF0000)
    b.permissions = discord.Permissions(ban_members=True)
    changes = fmt.role_changes(a, b)
    assert "Name: `Old` → `New`" in changes and "Color: `Default` → `#FF0000`" in changes
    assert "Permissions Added: Ban Members" in changes
    assert fmt.role_changes(a, a) == []
    assert "Permissions Removed" in fmt.role_changes(b, a)[-1]


def test_role_cards_show_who_did_it_the_details_and_the_danger():
    r = role(2, "VIP", color=0x00FF00)
    r.permissions, r.position = discord.Permissions(administrator=True), 4
    mod = member(9, "mod")
    created = fmt.role_created(r, mod)
    assert created.color.value == 0x00FF00 and created.author.name == "mod"  # the header is who did it
    assert created.title == "Role Created" and detail(created, "Created By") == "<@9>"
    assert detail(created, "Properties") == "#00FF00 • Position 4"
    assert detail(created, "Elevated Permissions") == "Administrator" and created.footer.text == "Role ID: 2"
    deleted = fmt.role_deleted(role(2, "VIP"), mod, "Antinuke: Mass Role Delete")
    assert deleted.title == "Role Deleted" and detail(deleted, "Role") == "`@VIP`"
    assert detail(deleted, "Reason") == "Antinuke: Mass Role Delete"
    updated = fmt.role_updated(r, ["Name: `a` → `b`"], mod)
    assert updated.title == "Role Updated" and detail(updated, "Name") == "`a` → `b`"


def test_channel_cards_name_the_kind_category_and_who_did_it():
    cat = SimpleNamespace(name="Staff")
    text = MagicMock(spec=discord.TextChannel, id=4, mention="<#4>", category=cat, guild=SimpleNamespace(icon=None, name="S"),
                      topic="staff only", nsfw=False, slowmode_delay=5, position=3)
    text.name = "chat"
    voice = MagicMock(spec=discord.VoiceChannel, id=5, mention="<#5>", category=None, guild=SimpleNamespace(icon=None, name="S"),
                      position=1, nsfw=False, slowmode_delay=0, topic=None)
    voice.name = "Lounge"
    created = fmt.channel_created(text, member(9, "mod"))
    assert created.title == "Channel Created" and detail(created, "Channel") == "<#4>"
    assert detail(created, "Created By") == "<@9>" and detail(created, "Category") == "Staff"
    assert detail(created, "Type") == "Text Channel • 5s slowmode" and detail(created, "Topic") == "staff only"
    assert created.footer.text == "Channel ID: 4"
    deleted = fmt.channel_deleted(voice)
    assert deleted.title == "Channel Deleted" and detail(deleted, "Channel") == "`#Lounge`"
    assert detail(deleted, "Category") == "None"


def test_channel_diffs():
    def chan(**kw):
        base = dict(name="a", category=None, topic=None, slowmode_delay=0, nsfw=False, user_limit=0, overwrites={})
        base.update(kw)
        return SimpleNamespace(**base)

    target = Obj(id=8, mention="<@&8>")
    changes = fmt.channel_changes(chan(), chan(name="b", slowmode_delay=5, topic="hi", overwrites={target: object()}))
    assert "Name: `#a` → `#b`" in changes and "Slowmode: `0s` → `5s`" in changes
    assert any(c.startswith("Topic:") for c in changes) and "Permission Overwrites: <@&8>" in changes
    assert fmt.channel_changes(chan(), chan()) == []


def test_server_diffs_and_cards():
    def guild(**kw):
        base = dict(name="S", vanity_url_code=None, icon=None, banner=None, id=1,
                    verification_level=discord.VerificationLevel.low)
        base.update(kw)
        return SimpleNamespace(**base)

    changes = fmt.server_changes(guild(), guild(name="T", verification_level=discord.VerificationLevel.high))
    assert "Name: `S` → `T`" in changes and any("Verification:" in c for c in changes)
    assert fmt.server_changes(guild(), guild()) == []
    card = fmt.server_updated(guild(), changes, member(9, "mod"))
    assert card.footer.text == "Server ID: 1" and card.title == "Server Updated"
    assert detail(card, "Updated By") == "<@9>" and detail(card, "Name") == "`S` → `T`"


def test_invite_and_emoji_cards():
    inv = SimpleNamespace(code="abc", channel=SimpleNamespace(mention="<#1>"), inviter=member(9, "mod"), max_uses=5,
                          max_age=7200, guild=SimpleNamespace(icon=None, name="S"), uses=3, temporary=False)
    e = fmt.invite_created(inv)
    assert e.title == "Invite Created" and detail(e, "Code") == "`abc`"
    assert detail(e, "Limits") == "5 uses • Expires in 2 hours"
    gone = fmt.invite_deleted(inv)
    assert gone.title == "Invite Deleted" and detail(gone, "Uses") == "3"
    forever = fmt.invite_created(SimpleNamespace(**{**inv.__dict__, "max_uses": 0, "max_age": 0}))
    assert detail(forever, "Limits") == "Unlimited uses • Never expires"
    emoji = SimpleNamespace(name="a", __str__=lambda s: "<:a:1>")
    emoji_card = fmt.emojis_changed(SimpleNamespace(id=1, icon=None, name="S"), [emoji], [SimpleNamespace(name="gone")])
    assert "`:a:`" in detail(emoji_card, "Added (1)") and detail(emoji_card, "Removed (1)") == "`:gone:`"


def test_voice_changes_are_feed_lines():
    ch1 = SimpleNamespace(id=1, mention="<#1>", name="Lounge", members=[1, 2])
    ch2 = SimpleNamespace(id=2, mention="<#2>", name="Gaming")
    state = lambda ch, mute=False, deaf=False: SimpleNamespace(channel=ch, mute=mute, deaf=deaf)  # noqa: E731
    m = member()
    joined = fmt.voice_embed(m, state(None), state(ch1))
    assert joined.title == "Voice Joined" and detail(joined, "Channel") == "<#1>" and detail(joined, "Member") == "<@7>"
    left = fmt.voice_embed(m, state(ch1), state(None))
    assert left.title == "Voice Left" and detail(left, "Channel") == "<#1>"
    moved = fmt.voice_embed(m, state(ch1), state(ch2))
    assert moved.title == "Voice Moved" and detail(moved, "From") == "<#1>" and detail(moved, "To") == "<#2>"
    muted = fmt.voice_embed(m, state(ch1), state(ch1, mute=True))
    assert muted.title == "Voice Server Muted" and detail(muted, "Channel") == "<#1>"
    assert fmt.voice_embed(m, state(ch1), state(ch1)) is None


def cmd_ctx(content=",ban @x spam", name="ban", invoked="ban"):
    return SimpleNamespace(message=SimpleNamespace(content=content, id=900, jump_url="https://discord.com/channels/10/5/900"),
                           channel=SimpleNamespace(mention="<#5>"), author=member(),
                           command=SimpleNamespace(name=name, qualified_name=name, aliases=["b"], cog_name="Moderation"), invoked_with=invoked)


def _card_text(card) -> str:
    return "\n".join([card.description or ""] + [f"{f.name}: {f.value}" for f in card.fields] + [card.footer.text or ""])


def test_a_command_gets_its_own_card():
    card = fmt.command_used(cmd_ctx(), "Admin", "@Staff", rank=3, ms=84.4)
    assert card.author.name == "ham" and card.description is None
    assert card.title == "Command Executed"
    assert detail(card, "Command") == "`,ban @x spam`"
    assert detail(card, "Channel") == "<#5> ([Jump](https://discord.com/channels/10/5/900))"
    assert detail(card, "Permission") == "Admin"
    assert detail(card, "Granted By") == "@Staff"
    assert card.footer.text == "User ID: 7 • 84 ms" and card.color.value == Colors.approve
    assert "6.2s" in _card_text(fmt.command_used(cmd_ctx(), "None", "-", ms=6175))
    assert detail(fmt.command_used(cmd_ctx("a\nb"), "None", "-"), "Command") == "`a b`"
    direct = fmt.command_used(cmd_ctx(), "Owner", "Permissions attached to user")
    assert detail(direct, "Permission") == "Owner"
    assert detail(direct, "Granted By") == "Direct"


def test_a_failed_command_says_why_in_red():
    card = fmt.command_used(cmd_ctx(), "None", "-", error="You need the Admin permission level")
    assert card.title == "Command Failed"
    assert detail(card, "Error") == "You need the Admin permission level"
    assert card.color.value == Colors.deny



def test_bulk_delete_transcript_is_oldest_first():
    first, second = message(content="one", mid=1), message(content="two", mid=2)
    lines = fmt.transcript([second, first]).splitlines()
    assert lines[0].endswith("ham: one") and lines[1].endswith("ham: two")
    card = fmt.bulk_deleted([first, second])
    assert card.title == "Messages Purged"
    fields = {f.name: f.value for f in card.fields}
    assert fields["Channel"] == "<#30>" and fields["Deleted"] == "2 messages"
    assert fields["Authors"] == "<@7> (2)"
    assert card.footer.text == "Channel ID: 30 • Transcript attached"


def test_a_burst_of_deletions_is_one_card_with_the_names():
    roles = [role(i, f"rollback-test-role-{i}") for i in range(1, 31)]
    card = fmt.grouped("role_delete", roles, member(9, "mod"), "Antinuke rollback test")
    assert card.color.value == Colors.error and card.author.name == "mod"
    assert card.title == "Roles Deleted" and detail(card, "Count") == "30"
    assert detail(card, "Deleted By") == "<@9>"
    assert detail(card, "Roles (30)").startswith("`@rollback-test-role-1`, `@rollback-test-role-2`")
    assert detail(card, "Roles (30)").endswith("+5 more")
    assert detail(card, "Reason") == "Antinuke rollback test"
    made = fmt.grouped("role_create", roles[:2])
    assert made.title == "Roles Created" and detail(made, "Roles (2)") == "<@&1> <@&2>"


def test_case_cards_follow_the_same_shape():
    case = fmt.case_card(12, "ban", member(5, "bad"), member(9, "mod"), "raid")
    assert case.author.name == "bad" and case.title == "Ban"
    assert detail(case, "Target") == "<@5>" and detail(case, "Moderator") == "<@9>" and detail(case, "Reason") == "raid"
    assert case.footer.text == "User ID: 5"  # bans show no case number
    kick = fmt.case_card(14, "kick", member(5, "bad"), member(9, "mod"), "raid")
    assert kick.title == "Case #14 — Kick" and kick.footer.text == "User ID: 5 • Case: #14"
    by_id = fmt.case_card(13, "unban", discord.Object(5), member(9, "mod"), None)
    assert by_id.title == "Unban" and detail(by_id, "Target") == "<@5>" and detail(by_id, "Reason") == "None"


# ------------------------------------------------------------------ who did it (audit log)

def audit_guild(entries, *, allowed=True):
    async def audit_logs(limit, action):
        for entry in entries:
            yield entry
    guild = make_guild(view_audit_log=allowed)
    guild.audit_logs = audit_logs
    return guild


def entry(target_id, user, *, age=2, reason=None, **extra):
    return SimpleNamespace(target=SimpleNamespace(id=target_id), user=user, reason=reason,
                           created_at=discord.utils.utcnow() - timedelta(seconds=age), extra=SimpleNamespace(**extra))


def test_audit_actor_finds_a_recent_matching_entry():
    mod = member(9, "mod")
    guild = audit_guild([entry(1, member(8)), entry(5, mod, reason="spam")])
    assert asyncio.run(fmt.audit_actor(guild, discord.AuditLogAction.ban, 5)) == (mod, "spam")


def test_audit_actor_ignores_old_entries_missing_access_and_errors():
    mod = member(9, "mod")
    assert asyncio.run(fmt.audit_actor(audit_guild([entry(5, mod, age=600)]), discord.AuditLogAction.ban, 5)) == (None, None)
    assert asyncio.run(fmt.audit_actor(audit_guild([entry(5, mod)], allowed=False), discord.AuditLogAction.ban, 5)) == (None, None)

    guild = make_guild(view_audit_log=True)

    def boom(limit, action):
        raise discord.Forbidden(MagicMock(status=403, reason="no"), "nope")
    guild.audit_logs = boom
    assert asyncio.run(fmt.audit_actor(guild, discord.AuditLogAction.ban, 5)) == (None, None)


def test_audit_actor_can_require_extra_details_to_match():
    mod = member(9, "mod")
    guild = audit_guild([entry(5, mod, channel=SimpleNamespace(id=1)), entry(5, member(8, "other"), channel=SimpleNamespace(id=2))])
    found, _ = asyncio.run(fmt.audit_actor(guild, discord.AuditLogAction.message_delete, 5,
                                           check=lambda e: e.extra.channel.id == 2))
    assert found.id == 8


# ------------------------------------------------------------------ listeners end to end

def test_deleted_message_is_posted_to_the_message_channel_only_when_there_is_one():
    async def go():
        channel = text_channel(1, "message-logs")
        guild = make_guild([channel])
        cog, _ = make_cog({"messages": 1})
        m = message()
        m.guild = guild
        await cog.on_message_delete(m)
        embed = channel.send.await_args.kwargs["embed"]
        assert embed.author.name == "ham" and embed.title == "Message Deleted"
        assert detail(embed, "Author") == "<@7>" and detail(embed, "Channel") == "<#30>"

        empty_cog, _ = make_cog({})
        guild_without = make_guild([])
        m2 = message()
        m2.guild = guild_without
        await empty_cog.on_message_delete(m2)  # nothing set: quietly nothing
    asyncio.run(go())


def test_bots_and_ignored_sources_are_not_logged():
    async def go():
        channel = text_channel(1, "message-logs")
        guild = make_guild([channel])
        cog, _ = make_cog({"messages": 1, "ignore": {"channels": [30], "users": []}})
        bot_msg = message(author=member(bot=True))
        bot_msg.guild = guild
        await cog.on_message_delete(bot_msg)
        ignored = message()
        ignored.guild = guild
        await cog.on_message_delete(ignored)
        await cog.on_message_edit(message(content="a"), SimpleNamespace(**{**vars(message(content="b")), "guild": guild}))
        channel.send.assert_not_awaited()
    asyncio.run(go())


def test_no_audit_log_lookup_when_nothing_would_be_logged(monkeypatch):
    async def go():
        calls = []

        async def spy(*a, **k):
            calls.append(a)
            return None, None
        monkeypatch.setattr(fmt, "audit_actor", spy)
        cog, _ = make_cog({})
        m = message()
        m.guild = make_guild([])
        await cog.on_message_delete(m)
        await cog.on_member_ban(m.guild, member())
        assert calls == []
    asyncio.run(go())


def test_bans_get_the_unban_button_and_the_moderator(monkeypatch):
    async def go():
        channel = text_channel(1, "mod-logs")
        guild = audit_guild([entry(5, member(9, "mod"), reason="raid")])
        guild.text_channels, guild.get_channel = [channel], {1: channel}.get
        cog, _ = make_cog({"bans": 1})
        await cog.on_member_ban(guild, member(5, "bad"))
        kwargs = channel.send.await_args.kwargs
        banned = kwargs["embed"]
        assert banned.title == "Member Banned" and detail(banned, "Moderator") == "<@9>" and detail(banned, "Reason") == "raid"
        button = kwargs["view"].children[0]
        assert button.item.label == "Unban" and button.item.custom_id == "banlog:10:5:1"
    asyncio.run(go())


def test_a_kick_goes_to_the_moderation_channel_and_a_plain_leave_to_the_leave_log():
    async def go():
        mod, left = text_channel(1, "mod-logs"), text_channel(2, "member-logs")
        guild = audit_guild([entry(5, member(9, "mod"), reason="spam")])
        guild.text_channels, guild.get_channel = [mod, left], {1: mod, 2: left}.get
        cog, _ = make_cog({"bans": 1, "members": 2})
        m = member(5, "gone")
        m.guild = guild
        await cog.on_member_remove(m)
        assert mod.send.await_args.kwargs["embed"].title == "Member Kicked"
        left.send.assert_not_awaited()

        guild2 = audit_guild([])
        guild2.text_channels, guild2.get_channel = [mod, left], {1: mod, 2: left}.get
        m2 = member(6, "left")
        m2.guild = guild2
        await cog.on_member_remove(m2)
        assert left.send.await_args.kwargs["embed"].title == "Member Left"
    asyncio.run(go())


def test_role_changes_are_merged_into_one_log(monkeypatch):
    async def go():
        monkeypatch.setattr(asyncio, "sleep", AsyncMock())
        channel = text_channel(1, "role-logs")
        guild = make_guild([channel])
        cog, _ = make_cog({"roles": 1})
        a, b, c = role(2, "A"), role(3, "B"), role(4, "C")
        m = member()
        before = SimpleNamespace(**{**vars(m), "roles": [], "guild": guild})
        step1 = SimpleNamespace(**{**vars(m), "roles": [a], "guild": guild})
        step2 = SimpleNamespace(**{**vars(m), "roles": [a, b, c], "guild": guild})
        await cog.on_member_update(before, step1)
        await cog.on_member_update(step1, step2)
        await asyncio.gather(*[t for t in cog._role_update_tasks.values()], return_exceptions=True)
        assert channel.send.await_count == 1
        embed = channel.send.await_args.kwargs["embed"]
        assert embed.title == "Roles Updated" and embed.author.name == "ham"
        assert [f.name for f in embed.fields] == ["Member", "Added (3)"]
        assert embed.fields[0].value == "<@7>"
        added = embed.fields[1]
        assert added.name == "Added (3)" and added.value == "<@&2> <@&3> <@&4>"
        assert not any(f.name.startswith("Removed") for f in embed.fields)
    asyncio.run(go())


def test_a_burst_of_role_deletions_is_one_card_that_grows(monkeypatch):
    async def go():
        monkeypatch.setattr(L, "BURST_WAIT", 0.01)
        channel = text_channel(1, "role-logs")
        posted = SimpleNamespace(edit=AsyncMock())
        channel.send.return_value = posted
        guild = make_guild([channel])
        cog, _ = make_cog({"roles": 1})
        roles = []
        for i in range(1, 7):
            r = role(i, f"rollback-test-role-{i}")
            r.guild, r.position = guild, 1
            roles.append(r)
        await asyncio.gather(*(cog.on_guild_role_delete(r) for r in roles[:5]))
        assert channel.send.await_count == 1
        assert detail(channel.send.await_args.kwargs["embed"], "Count") == "5"
        await cog.on_guild_role_delete(roles[5])  # a straggler a moment later joins the same card
        assert channel.send.await_count == 1
        assert detail(posted.edit.await_args.kwargs["embed"], "Count") == "6"
    asyncio.run(go())


def test_a_single_deletion_still_gets_its_own_card(monkeypatch):
    async def go():
        monkeypatch.setattr(L, "BURST_WAIT", 0.01)
        channel = text_channel(1, "channel-logs")
        guild = make_guild([channel])
        cog, _ = make_cog({"channels": 1})
        gone = MagicMock(spec=discord.TextChannel, id=4, mention="<#4>", category=None, guild=guild, position=2,
                         nsfw=False, slowmode_delay=0)
        gone.name = "chat"
        await cog.on_guild_channel_delete(gone)
        embed = channel.send.await_args.kwargs["embed"]
        assert embed.title == "Channel Deleted" and detail(embed, "Channel") == "`#chat`"
    asyncio.run(go())


def test_timeouts_use_the_moderation_channel_and_fall_back_to_members():
    async def go():
        mod, members = text_channel(1, "mod-logs"), text_channel(2, "member-logs")
        guild = make_guild([mod, members])
        until = discord.utils.utcnow() + timedelta(hours=1)
        m = member()
        before = SimpleNamespace(**{**vars(m), "guild": guild})
        after = SimpleNamespace(**{**vars(m), "guild": guild, "timed_out_until": until})
        cog, _ = make_cog({"bans": 1, "members": 2})
        await cog.on_member_update(before, after)
        assert mod.send.await_count == 1 and members.send.await_count == 0
        cog2, _ = make_cog({"bans": OFF, "members": 2})
        await cog2.on_member_update(before, after)
        assert members.send.await_count == 1
    asyncio.run(go())


def test_a_bans_channel_only_gets_bans_timeouts_go_to_the_member_log():
    async def go():
        bans, members = text_channel(1, "bans"), text_channel(2, "member-logs")
        guild = make_guild([bans, members])
        until = discord.utils.utcnow() + timedelta(hours=1)
        m = member()
        before = SimpleNamespace(**{**vars(m), "guild": guild})
        after = SimpleNamespace(**{**vars(m), "guild": guild, "timed_out_until": until})
        cog, _ = make_cog({})  # nothing set: both picked up by name, like the screenshot's server
        await cog.on_member_update(before, after)
        bans.send.assert_not_awaited()
        sent = members.send.await_args.kwargs["embed"]
        assert sent.title == "Member Timed Out" and detail(sent, "Target") == "<@7>"
        for name in ("ban-logs", "🔨│bans", "BANS"):
            assert L.bans_only(SimpleNamespace(name=name))
        assert not L.bans_only(SimpleNamespace(name="mod-logs"))
    asyncio.run(go())


def test_timeouts_can_have_their_own_channel():
    async def go():
        mod, mutes = text_channel(1, "mod-logs"), text_channel(2, "mute-logs")
        guild = make_guild([mod, mutes])
        m = member()
        before = SimpleNamespace(**{**vars(m), "guild": guild})
        after = SimpleNamespace(**{**vars(m), "guild": guild,
                                   "timed_out_until": discord.utils.utcnow() + timedelta(hours=1)})
        cog, _ = make_cog({})
        await cog.on_member_update(before, after)
        assert mutes.send.await_count == 1 and mod.send.await_count == 0
        assert canon("mutes") == canon("timeout") == "timeouts"
    asyncio.run(go())


def test_a_kick_skips_a_bans_only_channel_and_goes_with_the_leaves():
    async def go():
        bans, joins = text_channel(1, "bans"), text_channel(2, "join-logs")
        guild = audit_guild([entry(5, member(9, "mod"), reason="spam")])
        guild.text_channels, guild.get_channel = [bans, joins], {1: bans, 2: joins}.get
        cog, _ = make_cog({})
        gone = member(5, "gone")
        gone.guild = guild
        await cog.on_member_remove(gone)
        bans.send.assert_not_awaited()
        sent = joins.send.await_args.kwargs["embed"]
        assert sent.title == "Member Kicked" and detail(sent, "Target") == "<@5>" and detail(sent, "Moderator") == "<@9>"
    asyncio.run(go())


def test_actions_the_bot_did_for_a_command_credit_whoever_ran_it():
    mod = member(145140603963414941, "web3_w2z")
    guild = SimpleNamespace(me=Obj(id=2), get_member=lambda uid: mod if uid == mod.id else None)
    bot = Obj(id=2)
    assert fmt.on_behalf(guild, bot, "web3_w2z (145140603963414941): spamming") == (mod, "spamming")
    assert fmt.on_behalf(guild, bot, "web3_w2z (145140603963414941): None") == (mod, None)  # old "no reason"
    assert fmt.on_behalf(guild, bot, "web3_w2z (145140603963414941)") == (mod, None)
    assert fmt.on_behalf(guild, bot, "softban by web3_w2z (145140603963414941): raid") == (mod, "softban: raid")
    assert fmt.on_behalf(guild, bot, "Antinuke: Mass Ban") == (bot, "Antinuke: Mass Ban")  # the bot's own doing
    assert fmt.on_behalf(guild, bot, "ghost (999999999999999999): x") == (bot, "ghost (999999999999999999): x")
    other = member(9, "someone")
    assert fmt.on_behalf(guild, other, "web3_w2z (145140603963414941): x") == (other, "web3_w2z (145140603963414941): x")


def test_audit_reasons_say_who_asked():
    from core.utils import audit_reason
    who = Obj(id=145140603963414941, name="web3_w2z")  # prints as its name, like a discord.User
    assert audit_reason(who, "spam") == "web3_w2z (145140603963414941): spam"
    assert audit_reason(who) == "web3_w2z (145140603963414941)"
    assert audit_reason(who, "raid", "softban") == "softban by web3_w2z (145140603963414941): raid"
    assert len(audit_reason(who, "x" * 2000)) <= 512


def test_command_logging_respects_ignores_and_names_the_rank(monkeypatch):
    async def go():
        channel = text_channel(1, "command-logs")
        guild = make_guild([channel])
        guild.owner_id = 77
        cog, _ = make_cog({"commands": 1, "ignore": {"users": [8]}})
        cog.bot.owner_ids = frozenset()
        author = member(77, "owner")
        ctx = SimpleNamespace(guild=guild, author=author, channel=SimpleNamespace(id=3, mention="<#3>"),
                              message=SimpleNamespace(content=",ping", id=1, jump_url="https://x/y"),
                              command=SimpleNamespace(name="ping", qualified_name="ping", aliases=[], cog_name="Utility"),
                              invoked_with="ping")
        await cog.on_command_completion(ctx)
        card = channel.send.await_args.kwargs["embed"]
        assert detail(card, "Command") == "`,ping`" and "User ID: 77" in card.footer.text
        assert channel.send.await_args.kwargs["allowed_mentions"].users is False  # a log card never pings
        channel.send.reset_mock()
        ctx.author = member(8, "ignored")
        await cog.on_command_completion(ctx)
        channel.send.assert_not_awaited()
    asyncio.run(go())


def _command_setup():
    channel = text_channel(1, "command-logs")
    guild = make_guild([channel])
    guild.owner_id = 77
    cog, _ = make_cog({"commands": 1})
    cog.bot.owner_ids = frozenset()
    ctx = SimpleNamespace(guild=guild, author=member(77, "owner"), channel=SimpleNamespace(id=3, mention="<#3>"),
                          message=SimpleNamespace(content=",ban @x", id=1, jump_url="https://x/y"),
                          command=SimpleNamespace(name="ban", qualified_name="ban", aliases=[], cog_name="Moderation"),
                          invoked_with="ban")
    return channel, cog, ctx


def test_the_command_line_says_how_long_it_took():
    async def go():
        channel, cog, ctx = _command_setup()
        await cog.on_command(ctx)
        await cog.on_command_completion(ctx)
        assert channel.send.await_args.kwargs["embed"].footer.text.endswith("ms")
    asyncio.run(go())


def test_failed_commands_get_a_line_with_the_reason():
    async def go():
        channel, cog, ctx = _command_setup()
        await cog.on_command(ctx)
        await cog.on_command_error(ctx, UserError("that member is above you"))
        result = lambda: detail(channel.send.await_args.kwargs["embed"], "Error")  # noqa: E731
        assert result() == "that member is above you"
        await cog.on_command_error(ctx, commands.CommandInvokeError(ValueError("boom")))
        assert result() == "ValueError: details withheld" and channel.send.await_count == 2  # a card per command
        await cog.on_command_error(ctx, commands.MissingRequiredArgument(SimpleNamespace(name="member",
                                                                                         displayed_name="member")))
        assert channel.send.await_count == 2  # a usage slip: no card
    asyncio.run(go())


def test_noise_is_not_logged_as_a_failed_command():
    async def go():
        channel, cog, ctx = _command_setup()
        for noise in (Ignored(), commands.CommandNotFound(), commands.CommandOnCooldown(commands.Cooldown(1, 5), 3, commands.BucketType.user)):
            await cog.on_command_error(ctx, noise)
        ctx.command = None  # a message that only looked like a command
        await cog.on_command_error(ctx, commands.BadArgument("x"))
        channel.send.assert_not_awaited()
    asyncio.run(go())


def test_send_helper_for_other_cogs_posts_to_the_named_category():
    async def go():
        channel = text_channel(1, "server-logs")
        cog, _ = make_cog({"server": 1})
        guild = make_guild([channel])
        assert await cog.send(guild, "server", discord.Embed(description="x")) is True
        assert await cog.send(guild, "moderation", discord.Embed(description="x")) is False
        channel.send.side_effect = discord.Forbidden(MagicMock(status=403, reason="no"), "x")
        assert await cog.send(guild, "server", discord.Embed(description="x")) is False
    asyncio.run(go())


# ------------------------------------------------------------------ ,logs commands

def command_ctx(guild, cfg_cog):
    ctx = MagicMock()
    ctx.guild = guild
    ctx.clean_prefix = ","
    ctx.approve, ctx.send = AsyncMock(), AsyncMock()
    return ctx


def test_set_command_accepts_a_channel_off_auto_and_all(monkeypatch):
    async def go():
        target = text_channel(1, "logs-here")
        guild = make_guild([target])
        cog, store = make_cog()
        ctx = command_ctx(guild, cog)
        monkeypatch.setattr(commands.TextChannelConverter, "convert", AsyncMock(return_value=target))
        await cog.logs_set.callback(cog, ctx, "mod", "#logs-here")
        assert store["logs"]["bans"] == 1
        await cog.logs_set.callback(cog, ctx, "Messages", "off")
        assert store["logs"]["messages"] == OFF
        await cog.logs_set.callback(cog, ctx, "messages", "auto")
        assert store["logs"]["messages"] is None
        await cog.logs_set.callback(cog, ctx, "all", "#logs-here")
        assert all(store["logs"][k] == 1 for k in L.TYPES)
        assert "all logs" in ctx.approve.await_args.args[0]
    asyncio.run(go())


def test_set_command_rejects_unknown_categories_and_channels_it_cannot_post_in(monkeypatch):
    async def go():
        quiet = text_channel(1, "locked", can_send=False)
        guild = make_guild([quiet])
        cog, _ = make_cog()
        ctx = command_ctx(guild, cog)
        with pytest.raises(UserError, match="Unknown category"):
            await cog.logs_set.callback(cog, ctx, "bogus", "off")
        monkeypatch.setattr(commands.TextChannelConverter, "convert", AsyncMock(return_value=quiet))
        with pytest.raises(UserError, match="Embed Links"):
            await cog.logs_set.callback(cog, ctx, "messages", "#locked")
    asyncio.run(go())


def test_ignore_list_add_remove_and_duplicates():
    async def go():
        cog, store = make_cog()
        guild = make_guild([])
        ctx = command_ctx(guild, cog)
        channel = text_channel(5, "ignored")
        await cog._toggle_ignore(ctx, channel, True)
        await cog._toggle_ignore(ctx, member(8), True)
        assert store["logs"]["ignore"] == {"channels": [5], "users": [8]}
        with pytest.raises(UserError, match="already ignored"):
            await cog._toggle_ignore(ctx, channel, True)
        await cog._toggle_ignore(ctx, channel, False)
        assert store["logs"]["ignore"]["channels"] == []
        with pytest.raises(UserError, match="not ignored"):
            await cog._toggle_ignore(ctx, channel, False)
    asyncio.run(go())


def test_test_command_reports_working_broken_and_unset_categories():
    async def go():
        good, broken = text_channel(1, "message-logs"), text_channel(2, "role-logs")
        broken.send.side_effect = discord.Forbidden(MagicMock(status=403, reason="no"), "x")
        guild = make_guild([good, broken])
        cog, _ = make_cog({"messages": 1, "roles": 2})
        ctx = command_ctx(guild, cog)
        ctx.author = member()
        await cog.logs_test.callback(cog, ctx)
        report = ctx.send.await_args.kwargs["embed"]
        assert "Messages → <#1>" in report.description and "Couldn't post in: Roles" in report.description
        assert "Not set:" in report.description and report.color.value == Colors.error
    asyncio.run(go())


def test_cleanup_names_leftover_catch_alls_and_only_deletes_when_asked():
    """The server from the screenshots: an older general log still sitting there after the split."""
    async def go():
        old_general, mod, general = (text_channel(1, "server-logs"), text_channel(2, "mod-logs"),
                                     text_channel(3, "veil-utilities-logging"))
        for c in (old_general, mod, general):
            c.delete = AsyncMock()
        guild = make_guild([old_general, mod, general])
        cog, store = make_cog({"server": 3, "bans": 2})
        ctx = command_ctx(guild, cog)
        ctx.paginate = AsyncMock()

        await cog.logs_cleanup.callback(cog, ctx)
        description = ctx.paginate.await_args.args[0][0].description
        assert "<#1>" in description and "<#2>" not in description and "<#3>" not in description
        assert "logs cleanup delete" in description
        old_general.delete.assert_not_awaited()          # listed, never removed unasked

        await cog.logs_cleanup.callback(cog, ctx, "delete")
        old_general.delete.assert_awaited_once()
        mod.delete.assert_not_awaited() and general.delete.assert_not_awaited()
        assert "deleted **1** leftover log channel" in ctx.approve.await_args.args[0]
    asyncio.run(go())


def test_setup_lists_the_categories_that_share_a_channel_too():
    async def go():
        guild, _ = creating_guild()
        cog, store = make_cog()
        ctx = command_ctx(guild, cog)
        ctx.typing = MagicMock()
        ctx.typing.return_value.__aenter__ = AsyncMock()
        ctx.typing.return_value.__aexit__ = AsyncMock()
        await cog.logs_setup.callback(cog, ctx)
        description = ctx.send.await_args.kwargs["embed"].description
        for label in ("Messages", "Members", "Timeouts", "Joins & leaves", "Commands"):
            assert f"**{label}**" in description     # nothing looks dropped, even without a channel of its own
    asyncio.run(go())


def test_cleanup_only_reports_all_possibly_duplicate_channels():
    async def go():
        a, dup, other = text_channel(1, "message-logs"), text_channel(2, "message-logs"), text_channel(3, "general")
        for c in (a, dup, other):
            c.delete = AsyncMock()
        empty = SimpleNamespace(name="veil logs", channels=[], delete=AsyncMock())
        guild = make_guild([a, dup, other])
        guild.categories = [empty]
        cog, _ = make_cog()
        ctx = command_ctx(guild, cog)
        ctx.paginate = AsyncMock()
        await cog.logs_cleanup.callback(cog, ctx)
        for channel in (a, dup, other, empty):
            channel.delete.assert_not_awaited()
        description = ctx.paginate.await_args.args[0][0].description
        assert "<#1>" in description and "<#2>" in description
        assert "<#3>" not in description and "Nothing was deleted" in description
    asyncio.run(go())


# ------------------------------------------------------------------ the panel

def panel(cfg=None, channels=(), author=42):
    guild = make_guild(channels or [text_channel(1, "message-logs")])
    cog, store = make_cog(cfg)
    view = LogPanel(cog, guild, author, store["logs"])
    return view, cog, store, guild


def interaction():
    return SimpleNamespace(response=SimpleNamespace(edit_message=AsyncMock(), send_message=AsyncMock(), defer=AsyncMock(),
                                                    is_done=lambda: False),
                           edit_original_response=AsyncMock(), user=SimpleNamespace(id=42))


def test_panel_lists_every_category_and_starts_without_a_channel_picker():
    view, *_ = panel()
    assert [type(c) for c in view.children].count(KindSelect) == 1
    assert not any(isinstance(c, ChannelPick) for c in view.children)
    options = next(c for c in view.children if isinstance(c, KindSelect)).options
    assert [o.value for o in options] == list(L.TYPES)
    text = view.embed().description
    assert "💬 **Messages** — <#1> *(auto)*" in text and "🔐 **Role blacklist replies** — in the channel" in text
    buttons = {c.label: c for c in view.children if isinstance(c, L.PanelButton)}
    # nothing is greyed out: pressing Turn off or Auto without picking a category explains what to do instead
    assert not any(b.disabled for b in buttons.values())
    assert {"Create channels", "Turn off", "Auto", "Done", "Role blacklist: here"} == set(buttons)


def test_choosing_a_category_reveals_the_channel_picker():
    async def go():
        view, *_ = panel()
        it = interaction()
        await view.choose(it, "roles")
        assert any(isinstance(c, ChannelPick) for c in view.children)
        assert "▸ 🏷️ **Roles**" in view.embed().description
        assert [o.value for o in next(c for c in view.children if isinstance(c, KindSelect)).options if o.default] == ["roles"]
    asyncio.run(go())


def test_picking_a_channel_saves_it_but_refuses_one_the_bot_cannot_use():
    async def go():
        ok, locked = text_channel(1, "ok"), text_channel(2, "locked", can_send=False)
        view, cog, store, guild = panel(channels=[ok, locked])
        view.selected = "voice"
        it = interaction()
        await view.assign(it, 1)
        assert store["logs"]["voice"] == 1
        it2 = interaction()
        await view.assign(it2, 2)
        assert store["logs"]["voice"] == 1
        assert "Embed Links" in it2.response.send_message.await_args.args[0]
    asyncio.run(go())


def test_panel_off_and_auto_buttons_update_the_config():
    async def go():
        view, cog, store, _ = panel({"voice": 1})
        view.selected = "voice"
        await view.do_off(interaction())
        assert store["logs"]["voice"] == OFF and "`off`" in view.embed().description
        await view.do_auto(interaction())
        assert store["logs"]["voice"] is None
    asyncio.run(go())


def test_turn_off_and_auto_say_what_is_missing_before_a_category_is_picked():
    async def go():
        view, _, store, _ = panel()
        it = interaction()
        await view.do_off(it)
        message = it.response.send_message.await_args.args[0]
        assert "Pick a category" in message and store["logs"] == {}   # nothing changed behind the scenes
    asyncio.run(go())


def test_role_blacklist_replies_are_in_the_channel_until_the_server_turns_dms_on():
    async def go():
        view, cog, store, guild = panel()
        assert await cog.rbl_private(guild) is False           # the default: answer where the command was run
        it = interaction()
        await view.do_toggle_dm(it)
        assert store["logs"]["rbl_dm"] is True
        assert await cog.rbl_private(guild) is True
        assert "🔐 **Role blacklist replies** — DM'd" in view.embed().description
        await view.do_toggle_dm(interaction())
        assert store["logs"]["rbl_dm"] is False                # and it turns back off
    asyncio.run(go())


def test_panel_create_button_runs_setup_and_needs_the_permission():
    async def go():
        guild, created = creating_guild()
        cog, store = make_cog()
        view = LogPanel(cog, guild, 42, store["logs"])
        it = interaction()
        await view.do_create(it)
        assert len(created) == len(L.SETUP_KINDS)
        assert it.edit_original_response.await_args.kwargs["embed"].description.count("<#") >= len(L.SETUP_KINDS)

        locked_guild, _ = creating_guild(manage_channels=False)
        view2 = LogPanel(cog, locked_guild, 42, {})
        it2 = interaction()
        await view2.do_create(it2)
        assert "Manage Channels" in it2.response.send_message.await_args.args[0]
    asyncio.run(go())


def test_only_the_person_who_opened_the_panel_can_use_it():
    async def go():
        view, *_ = panel(author=42)
        stranger = interaction()
        stranger.guild = view.guild
        stranger.guild.owner_id = 42
        stranger.user = SimpleNamespace(id=99)
        stranger.client = SimpleNamespace(is_owner=AsyncMock(return_value=False))
        assert await view.interaction_check(stranger) is False
        owner = interaction()
        owner.guild = view.guild
        owner.user = SimpleNamespace(id=42)
        owner.client = SimpleNamespace(is_owner=AsyncMock(return_value=False))
        assert await view.interaction_check(owner) is True
        # An old panel no longer works after server ownership changes.
        owner.guild.owner_id = 100
        assert await view.interaction_check(owner) is False
    asyncio.run(go())


# ------------------------------------------------------------------ the unban / reban button

def button_interaction(user_id, *, rank_cfg=None, owner_id=100, admin=False):
    member_ = Obj(id=user_id, name="clicker", mention=f"<@{user_id}>",
                  guild_permissions=discord.Permissions.all() if admin else discord.Permissions.none())
    guild = SimpleNamespace(id=1, owner_id=owner_id, get_member=lambda uid: member_, unban=AsyncMock(), ban=AsyncMock())
    client = SimpleNamespace(get_guild=lambda gid: guild, is_owner=AsyncMock(return_value=False),
                             get_user=lambda uid: SimpleNamespace(name="target", id=uid),
                             db=SimpleNamespace(get_config=AsyncMock(return_value=rank_cfg or {})))
    return SimpleNamespace(guild=guild, user=member_, client=client,
                           response=SimpleNamespace(send_message=AsyncMock(), edit_message=AsyncMock()),
                           followup=SimpleNamespace(send=AsyncMock())), guild


def test_button_state_lives_in_the_custom_id_so_it_survives_restarts():
    button = BanLogButton(1, 123, True)
    assert button.item.label == "Unban" and button.item.style == discord.ButtonStyle.success
    assert button.item.custom_id == "banlog:1:123:1"
    reban = BanLogButton(1, 123, False)
    assert reban.item.label == "Reban" and reban.item.style == discord.ButtonStyle.danger
    match = BanLogButton.__discord_ui_compiled_template__.fullmatch("banlog:1:123:0")
    rebuilt = asyncio.run(BanLogButton.from_custom_id(None, None, match))
    assert (rebuilt.guild_id, rebuilt.user_id, rebuilt.is_banned) == (1, 123, False)


def test_button_is_for_admin_plus_not_discord_administrators_and_never_for_yourself():
    async def go():
        button = BanLogButton(1, 123, False)
        it, _ = button_interaction(999, admin=True)  # Discord admin, but no bot rank
        await button.callback(it)
        assert "**Admin** permission level or higher" in it.response.send_message.await_args.args[0]
        it.guild.ban.assert_not_awaited()

        me, _ = button_interaction(123, owner_id=123)  # the server owner is the target
        await button.callback(me)
        assert "cannot ban or unban yourself" in me.response.send_message.await_args.args[0]
    asyncio.run(go())


def test_admins_can_unban_and_the_button_flips_to_reban():
    async def go():
        it, guild = button_interaction(300, rank_cfg={"users": {"300": "admin"}})
        await BanLogButton(1, 123, True).callback(it)
        guild.unban.assert_awaited_once()
        flipped = it.response.edit_message.await_args.kwargs["view"].children[0]
        assert flipped.item.label == "Reban" and flipped.item.custom_id == "banlog:1:123:0"
        it.followup.send.assert_not_awaited()  # no extra message in the channel: the card says it

        it2, guild2 = button_interaction(300, rank_cfg={"users": {"300": "admin"}})
        await BanLogButton(1, 123, False).callback(it2)
        guild2.ban.assert_awaited_once()
        assert it2.response.edit_message.await_args.kwargs["view"].children[0].item.label == "Unban"
    asyncio.run(go())


def test_button_reports_discord_errors_instead_of_flipping():
    async def go():
        it, guild = button_interaction(300, rank_cfg={"users": {"300": "admin"}})
        guild.unban.side_effect = discord.NotFound(MagicMock(status=404, reason="x"), "unknown ban")
        await BanLogButton(1, 123, True).callback(it)
        assert "isn't banned any more" in it.response.send_message.await_args.args[0]
        it.response.edit_message.assert_not_awaited()
    asyncio.run(go())


def test_clicking_notes_it_on_the_card_and_the_unban_card_names_the_clicker():
    async def go():
        it, guild = button_interaction(300, rank_cfg={"users": {"300": "admin"}})
        logs, _ = make_cog({"bans": 1})
        it.client.get_cog = lambda name: logs if name == "Logging" else None
        it.message = SimpleNamespace(embeds=[discord.Embed(title="Member Banned")])
        await BanLogButton(1, 123, True).callback(it)
        edited = it.response.edit_message.await_args.kwargs["embed"]
        assert detail(edited, "Status").startswith("Unbanned by <@300> <t:")
        it.followup.send.assert_not_awaited()

        channel = text_channel(1, "mod-logs")
        g = make_guild([channel], gid=1)  # the audit log would say the bot did it: the click says who really did
        await logs.on_member_unban(g, member(123, "target"))
        card = channel.send.await_args.kwargs["embed"]
        assert card.title == "Member Unbanned" and detail(card, "Moderator") == "<@300>"
        assert detail(card, "Reason") == "Log button"
        assert logs.take_click(1, 123, "unban") is None  # used once
    asyncio.run(go())


def test_a_failed_click_is_forgotten():
    async def go():
        it, guild = button_interaction(300, rank_cfg={"users": {"300": "admin"}})
        logs, _ = make_cog()
        it.client.get_cog = lambda name: logs
        guild.unban.side_effect = discord.HTTPException(MagicMock(status=500, reason="x"), "down")
        await BanLogButton(1, 123, True).callback(it)
        assert "Couldn't unban **target**" in it.response.send_message.await_args.args[0]
        assert logs.take_click(1, 123, "unban") is None
    asyncio.run(go())


def test_the_cog_registers_the_button_so_old_ban_logs_keep_working():
    async def go():
        cog, _ = make_cog()
        await cog.cog_load()
        cog.bot.add_dynamic_items.assert_called_once_with(BanLogButton)
        await cog.cog_unload()
        cog.bot.remove_dynamic_items.assert_called_once_with(BanLogButton)
    asyncio.run(go())


# ------------------------------------------------------------------ other modules

def test_antinuke_alerts_go_to_the_channel_chosen_in_the_panel():
    from cogs.antinuke import Antinuke

    async def go():
        chosen = text_channel(1, "whatever-i-picked")
        guild = make_guild([chosen])
        logs, _ = make_cog({"antinuke": 1})
        cog = Antinuke.__new__(Antinuke)
        cog.bot = SimpleNamespace(get_cog=lambda name: logs if name == "Logging" else None)
        assert await cog._log_channel(guild, {}) is chosen
        own = text_channel(2, "own")
        guild2 = make_guild([own, chosen])
        assert await cog._log_channel(guild2, {"log": 2}) is own   # antinuke's own setting still wins
        cog.bot = SimpleNamespace()
        assert await cog._log_channel(guild, {}) is None
    asyncio.run(go())


def test_case_log_uses_the_log_card():
    from core.modlog import create_case

    async def go():
        sent = text_channel(1, "cases")
        guild = make_guild([sent])
        store = {"settings": {"modlog": 1}}
        bot = SimpleNamespace(db=SimpleNamespace(
            fetchone=AsyncMock(return_value={"n": 12}), execute=AsyncMock(),
            get_config=AsyncMock(side_effect=lambda gid, mod: store[mod])))
        mod, target = member(9, "mod"), member(5, "bad")
        assert await create_case(bot, guild, "ban", target, mod, "raid") == 12
        embed = sent.send.await_args.kwargs["embed"]
        assert embed.author.name == "bad" and embed.title == "Ban"
        assert detail(embed, "Target") == "<@5>" and detail(embed, "Moderator") == "<@9>" and detail(embed, "Reason") == "raid"
        assert embed.footer.text == "User ID: 5"
    asyncio.run(go())


# ------------------------------------------------------------------ the real bot

@pytest.fixture(scope="module")
def loaded_bot():
    previous_disable = pylogging.root.manager.disable
    pylogging.disable(pylogging.CRITICAL)
    loop = asyncio.new_event_loop()

    async def build():
        bot = Veil()
        await bot.__aenter__()  # initialize Discord's ready event without logging in
        await bot.db.connect()
        for ext in EXTENSIONS:
            await bot.load_extension(ext)
        for cog in bot.cogs.values():
            for attr in list(vars(cog).values()):
                if isinstance(attr, tasks.Loop):
                    attr.cancel()
        return bot

    bot = loop.run_until_complete(build())
    try:
        yield bot
    finally:
        # Other suites import these cog classes during collection. Bot.close()
        # unloads their modules, breaking later monkeypatch targets; close only
        # client resources here and drain the cancelled offline cog tasks.
        loop.run_until_complete(discord.AutoShardedClient.close(bot))
        loop.run_until_complete(bot.db.close())
        pending = asyncio.all_tasks(loop)
        for task in pending:
            task.cancel()
        if pending:
            loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        loop.close()
        pylogging.disable(previous_disable)


def test_real_bot_exposes_logs_with_its_aliases_and_subcommands(loaded_bot):
    logs = loaded_bot.get_command("logs")
    assert loaded_bot.get_command("log") is logs
    assert {c.name for c in logs.commands} >= {"set", "off", "auto", "setup", "test", "ignore", "cleanup"}
    assert loaded_bot.get_command("setuplogs") and loaded_bot.get_command("cleanuplogs")
    assert "BanLogButton" in {c.__name__ for c in loaded_bot._connection._view_store._dynamic_items.values()}


def test_every_log_command_needs_manage_server(loaded_bot):
    for cmd in [loaded_bot.get_command("logs"), *loaded_bot.get_command("logs").walk_commands(),
                loaded_bot.get_command("setuplogs")]:
        assert getattr(cmd.callback, "__veil_perms__", None) or cmd.checks, cmd.qualified_name


def test_setup_splits_the_old_catch_all_channel_and_files_log_channels_under_veil_logs():
    """The server from the screenshot: everything pointed at #veil-utilities-logging, log channels at the top."""
    async def go():
        veil = text_channel(1, "veil-utilities-logging")
        joins, bans, cmds, anti = (text_channel(2, "join-logs"), text_channel(3, "bans"),
                                   text_channel(4, "command-logs"), text_channel(5, "antinuke-logs"))
        general, roles = text_channel(6, "general"), text_channel(7, "roles")
        anti.category_id = 50
        guild, created = creating_guild([veil, joins, bans, cmds, anti, general, roles])
        guild.categories = [SimpleNamespace(id=50, name="VEIL LOGS")]
        shared = {k: 1 for k in ("messages", "members", "roles", "channels", "voice", "server")}
        cog, store = make_cog({**shared, "bans": 3, "commands": 4, "antinuke": 5})

        report = await cog.organize(guild)

        assert {c.name for c in report.created} == {"role-logs", "channel-logs", "voice-logs",
                                                    "mod-logs"}  # #bans is Ghost Vanguard's; #join-logs is reused
        assert all(kwargs["category"].id == 50 for _, kwargs in created)       # made inside the existing category
        assert store["logs"]["server"] == veil.id                              # the old catch-all becomes the general log
        assert not report.moved  # matching names alone do not establish that Veil owns a channel
        for ch in (joins, cmds, veil):
            ch.edit.assert_not_awaited()
        bans.edit.assert_not_awaited()                                         # another bot's channel: left alone
        anti.edit.assert_not_awaited()                                         # already there
        general.edit.assert_not_awaited()                                      # never touch non-log channels
        roles.edit.assert_not_awaited()
        assert not report.unused  # the old general log is replaced by a new one, listed nowhere and never deleted
        veil.delete.assert_not_awaited()
        assert store["logs"]["bans"] != 3 and store["logs"]["commands"] == 4  # #bans swapped for Veil's own
        assert store["logs"]["messages"] == veil.id                            # every odd category shares the general log
    asyncio.run(go())


def test_a_second_setup_changes_nothing():
    async def go():
        guild, created = creating_guild()
        cog, _ = make_cog()
        await cog.organize(guild)
        for ch, _ in created:
            ch.category_id = 99
        again = await cog.organize(guild)
        assert not again.created and not again.moved and not again.unused
    asyncio.run(go())


def test_a_channel_named_for_joins_beats_the_member_log_fallback():
    joins, members = text_channel(2, "join-logs"), text_channel(8, "member-logs")
    guild = make_guild([joins, members])
    assert L._channel_for(guild, {"members": 8}, "joinleave") is joins
    assert L._channel_for(guild, {"members": 8, "joinleave": OFF}, "joinleave") is None


def cat(cid, name, position):
    return SimpleNamespace(id=cid, name=name, position=position, edit=AsyncMock())


def test_veil_logs_is_moved_to_the_top_of_the_channel_list():
    async def go():
        guild, _ = creating_guild([text_channel(1, "message-logs")])
        text, voice, logs = cat(40, "Text Channels", 0), cat(41, "Voice Channels", 1), cat(50, "VEIL LOGS", 2)
        guild.categories = [text, voice, logs]
        cog, _ = make_cog()
        report = await cog.organize(guild)
        assert report.raised
        assert logs.edit.await_args.kwargs["position"] == 0
        text.edit.assert_not_awaited() and voice.edit.assert_not_awaited()
    asyncio.run(go())


def test_veil_logs_already_on_top_is_left_alone():
    async def go():
        guild, _ = creating_guild([text_channel(1, "message-logs")])
        logs, text = cat(50, "VEIL LOGS", 0), cat(40, "Text Channels", 1)
        guild.categories = [logs, text]
        cog, _ = make_cog()
        report = await cog.organize(guild)
        assert not report.raised and logs.edit.await_count == 0
    asyncio.run(go())


def everywhere_cog(guilds, global_cfg=None, authorized=lambda gid: True):
    cog, store = make_cog()
    store["global"] = dict(global_cfg or {})
    cog.bot.guilds = guilds
    cog.bot.is_authorized = authorized
    cog.bot.get_guild = lambda gid: next((g for g in guilds if g.id == gid), None)
    return cog, store


def test_setup_runs_in_every_server_it_may_work_in(monkeypatch):
    async def go():
        a, _ = creating_guild(gid=1)
        b, _ = creating_guild(gid=2)
        no_perms, _ = creating_guild(gid=3, manage_channels=False)
        unauthorized, _ = creating_guild(gid=4)
        cog, _ = everywhere_cog([a, b, no_perms, unauthorized], authorized=lambda gid: gid != 4)
        seen = []
        real = cog.organize

        async def spy(guild, kinds=None):
            seen.append(guild.id)
            return await real(guild, kinds)
        cog.organize = spy
        monkeypatch.setattr("core.devchannels.ensure", AsyncMock())
        totals = await cog.organize_everywhere(pause=0)
        assert seen == [1, 2]
        assert totals["servers"] == 2 and totals["skipped"] == 2 and totals["created"] == 16
    asyncio.run(go())


def test_automatic_setup_is_on_by_default_and_runs_once_per_start(monkeypatch):
    async def go():
        cog, _ = everywhere_cog([])
        assert await cog.auto_setup_enabled() is True
        cog.organize_everywhere = AsyncMock(return_value={"servers": 0, "created": 0, "moved": 0, "skipped": 0})
        await cog.on_ready()
        await cog.on_ready()  # a reconnect
        cog.organize_everywhere.assert_awaited_once()
    asyncio.run(go())


def test_automatic_setup_can_be_switched_off():
    async def go():
        cog, store = everywhere_cog([], {"auto_log_setup": False})
        cog.organize_everywhere = AsyncMock()
        await cog.on_ready()
        cog.organize_everywhere.assert_not_awaited()
    asyncio.run(go())


def test_a_new_server_is_set_up_when_the_bot_joins(monkeypatch):
    async def go():
        guild, _ = creating_guild(gid=7)
        cog, _ = everywhere_cog([guild])
        cog.organize = AsyncMock()
        monkeypatch.setattr(L.asyncio, "sleep", AsyncMock())
        await cog.on_guild_join(guild)
        cog.organize.assert_awaited_once_with(guild)
    asyncio.run(go())


def _setup_ctx(is_dev):
    ctx = MagicMock()
    ctx.approve = AsyncMock()
    ctx.typing = MagicMock(return_value=AsyncMock())
    ctx.author = SimpleNamespace(id=5)
    return ctx


def test_only_developers_switch_automatic_setup(monkeypatch):
    async def go():
        cog, store = everywhere_cog([])
        monkeypatch.setattr("core.perms.is_bot_developer", lambda user, bot: False)
        with pytest.raises(L.UserError):
            await cog._set_auto(_setup_ctx(False), "off")
        monkeypatch.setattr("core.perms.is_bot_developer", lambda user, bot: True)
        cog.organize_everywhere = AsyncMock(return_value={"servers": 3, "created": 4, "moved": 5, "skipped": 0})
        ctx = _setup_ctx(True)
        await cog._set_auto(ctx, "on")
        assert store["global"]["auto_log_setup"] is True
        assert "**3** server(s)" in ctx.approve.await_args.args[0]
        await cog._set_auto(ctx, "off")
        assert store["global"]["auto_log_setup"] is False
    asyncio.run(go())


def test_veil_stays_out_of_ghost_vanguards_log_channels():
    """Ghost Vanguard logs into #bans and #ghost-vanguard-logging. Veil never posts there, even if an older
    config points at one, and never moves them into VEIL LOGS."""
    gv_bans, gv_logs, mine = (text_channel(1, "bans"), text_channel(2, "ghost-vanguard-logging"),
                              text_channel(3, "mod-logs"))
    guild = make_guild([gv_bans, gv_logs, mine])
    assert L._channel_for(guild, {"bans": 1}, "bans") is mine  # the old setting is skipped
    assert L._channel_for(make_guild([gv_bans, gv_logs]), {"bans": 1, "server": 2}, "bans") is None
    assert L._channel_for(make_guild([gv_logs]), {"server": 2}, "server") is None
    assert not L._is_log_channel(gv_bans) and not L._is_log_channel(gv_logs)


def test_command_log_long_inputs_leave_room_for_the_outcome():
    ctx = cmd_ctx(",say " + "x" * 8000)
    card = fmt.command_used(ctx, "L" * 8000, "R" * 8000, error="Unable to complete the action")
    assert len(detail(card, "Command")) <= 1024
    assert all(len(field.value) <= 1024 for field in card.fields)
    assert detail(card, "Error") == "Unable to complete the action"
    assert detail(card, "Channel").endswith("([Jump](https://discord.com/channels/10/5/900))")
    assert card.timestamp is not None and card.footer.text == "User ID: 7"


def test_event_log_separates_summary_quote_and_details():
    card = fmt.entry_card(Colors.error, "A message was removed", quoted="message text",
                          details=[("Reason", "spam")], ids=[("Message ID", 123)])
    assert card.title == "Audit Entry"
    assert card.description == "A message was removed\n\nmessage text"
    assert detail(card, "Reason") == "spam"
    assert card.footer.text == "Message ID: 123" and card.timestamp is not None


def test_ghost_vanguard_category_is_neither_reused_nor_moved():
    async def go():
        other = text_channel(18, "mod-logs")
        other.category = SimpleNamespace(id=12, name="Ghost Vanguard Logs")
        other.category_id = 12
        guild, created = creating_guild([other])
        cog, store = make_cog()
        assert L.other_bots_channel(other)
        assert L._channel_for(guild, {}, "bans") is None
        report = await cog.organize(guild)
        other.edit.assert_not_awaited()
        other.delete.assert_not_awaited()
        assert store["logs"]["bans"] != other.id
        assert any(ch.name == "mod-logs" for ch in report.created)
        assert created
    asyncio.run(go())


def test_join_logging_waits_for_developer_approval(monkeypatch):
    async def go():
        guild, _ = creating_guild(gid=7)
        authorized = set()
        cog, _ = everywhere_cog([guild], authorized=lambda gid: gid in authorized)
        cog.organize = AsyncMock()
        ready, approval = asyncio.Event(), asyncio.Event()
        async def wait_for_approval(gid):
            ready.set()
            await approval.wait()
            return gid in authorized
        auth = SimpleNamespace(wait_for_pending_approval=wait_for_approval)
        cog.bot.get_cog = lambda name: auth if name == "Authorization" else None
        monkeypatch.setattr(L, "asyncio", SimpleNamespace(sleep=AsyncMock()))
        task = asyncio.create_task(cog.on_guild_join(guild))
        await asyncio.wait_for(ready.wait(), timeout=1)
        cog.organize.assert_not_awaited()
        authorized.add(guild.id)
        approval.set()
        await asyncio.wait_for(task, timeout=1)
        cog.organize.assert_awaited_once_with(guild)
    asyncio.run(go())


def test_message_edit_posts_quiet_detailed_card_and_respects_ignores():
    async def go():
        channel = text_channel(1, 'message-logs')
        guild = make_guild([channel])
        cog, store = make_cog({'messages': 1})
        before, after = message(content='old'), message(content='new')
        before.guild = after.guild = guild
        await cog.on_message_edit(before, after)
        kwargs = channel.send.await_args.kwargs
        assert kwargs['embed'].title == 'Message Edited'
        assert {f.name: f.value for f in kwargs['embed'].fields}['Before'] == 'old'
        assert kwargs['allowed_mentions'].everyone is False and kwargs['allowed_mentions'].users is False
        channel.send.reset_mock()
        store['logs']['ignore'] = {'channels': [after.channel.id]}
        await cog.on_message_edit(before, after)
        channel.send.assert_not_awaited()
    asyncio.run(go())


def test_vanguard_destinations_are_skipped_and_rejected_by_log_panel():
    async def go():
        other = text_channel(10, 'vanguard-security')
        ghost_parent = text_channel(11, 'message-logs')
        ghost_parent.category = SimpleNamespace(id=99, name='👻 Ghost Vanguard Logs')
        own = text_channel(12, 'message-logs')
        guild = make_guild([other, ghost_parent, own])
        cog, store = make_cog({'messages': 11})
        assert L.other_bots_channel(other) and L.other_bots_channel(ghost_parent)
        assert L._channel_for(guild, store['logs'], 'messages') is own
        assert describe(guild, store['logs'], 'messages') == '<#12> *(auto)*'
        panel = LogPanel(cog, guild, 100, dict(store['logs']))
        panel.selected = 'messages'
        it = SimpleNamespace(response=SimpleNamespace(send_message=AsyncMock()))
        await panel.assign(it, ghost_parent.id)
        it.response.send_message.assert_awaited_once()
        assert store['logs']['messages'] == 11  # legacy setting was not rewritten
    asyncio.run(go())


def test_cleanup_report_never_lists_vanguard_duplicate_channel():
    async def go():
        other = text_channel(10, 'message-logs')
        other.category = SimpleNamespace(id=99, name='Ghost Vanguard Logs')
        own = text_channel(12, 'message-logs')
        guild = make_guild([other, own])
        cog, _ = make_cog({'messages': own.id})
        ctx = SimpleNamespace(guild=guild, neutral=AsyncMock(), paginate=AsyncMock(), clean_prefix=',')
        await Logging.logs_cleanup.callback(cog, ctx)
        other.delete.assert_not_awaited()
        assert not ctx.paginate.await_count or '<#10>' not in str(ctx.paginate.await_args)
    asyncio.run(go())


def test_coexist_checklist_is_read_only_and_does_not_claim_to_control_ghost():
    async def go():
        channel = text_channel(1, 'message-logs')
        guild = make_guild([channel])
        cog, store = make_cog({'messages': 1})
        ctx = SimpleNamespace(guild=guild, send=AsyncMock())
        original = dict(store['logs'])
        await Logging.logs_coexist.callback(cog, ctx)
        text = ctx.send.await_args.kwargs['embed'].description
        assert 'turn overlapping categories off' in text and 'only read and'
        assert 'change its own settings' in text
        assert store['logs'] == original
        cog.bot.db.set_config.assert_not_awaited()
    asyncio.run(go())


def test_command_card_reports_partial_outcome_with_timing():
    ctx = cmd_ctx()
    ctx.command_log_outcome = "Updated 1 role(s) · 1 not confirmed"
    ctx.command_log_warning = True
    card = fmt.command_used(ctx, "Admin", "-", ms=1200)
    assert card.title == "Command Warning"
    assert detail(card, "Outcome") == "Updated 1 role(s) · 1 not confirmed (1.2s)"
    assert card.footer.text == "User ID: 7"
    assert card.colour.value == Colors.caution


def test_command_card_shows_level_sources_and_cancelled_outcome_without_a_jump():
    ctx = cmd_ctx()
    ctx.message.jump_url = None
    ctx.command_log_outcome = 'Network ban cancelled · nothing changed'
    card = fmt.command_used(ctx, 'Developer', 'Built-in', ms=1200)
    assert detail(card, 'Channel') == '<#5>'
    assert detail(card, 'Permission') == 'Developer'
    assert detail(card, 'Granted By') == 'Built-in'
    assert detail(card, 'Outcome') == 'Network ban cancelled · nothing changed (1.2s)'
    assert card.footer.text == 'User ID: 7'
    assert detail(fmt.command_used(ctx, 'None', '-'), 'Permission') == 'None'
    assert detail(fmt.command_used(ctx, 'None', '-'), 'Granted By') == '—'


def test_command_card_keeps_roles_clickable_without_ping_permissions():
    card = fmt.command_used(cmd_ctx(), 'Moderator', '<@&123456789012345678>')
    assert detail(card, 'Permission') == 'Moderator'
    assert detail(card, 'Granted By') == '<@&123456789012345678>'
    assert [field.name for field in card.fields] == ['Command', 'Channel', 'Permission', 'Granted By']
    assert [field.inline for field in card.fields] == [False, True, True, True]


@pytest.mark.parametrize("cfg,channels,expected", [
    ({}, [(1, "join-logs"), (2, "member-logs")], 2),
    ({"members": 3}, [(1, "join-logs"), (2, "member-logs"), (3, "custom")], 3),
    ({}, [(1, "join-logs")], 1),
    ({"members": OFF}, [(1, "join-logs"), (2, "member-logs")], None),
    ({"joinleave": OFF}, [(1, "join-logs"), (2, "member-logs")], 2),
])
def test_nickname_update_routes_to_members_or_allowed_fallback(cfg, channels, expected):
    async def go():
        guild = make_guild([text_channel(cid, name) for cid, name in channels])
        cog, _ = make_cog(cfg)
        before, after = member(), member()
        before.guild = after.guild = guild
        before.nick, after.nick = "old", "new"
        await cog.on_member_update(before, after)
        assert [ch.id for ch in guild.text_channels if ch.send.await_count] == ([expected] if expected else [])
    asyncio.run(go())


# ------------------------------------------------------------------ BanLogButton user exemptions & structured embeds

@pytest.mark.parametrize("authorized_uid", [843909457616044092, 1062243262909390988])
def test_ban_button_exempt_users_can_unban_and_reban_without_admin_rank(authorized_uid):
    from core import perms
    assert perms.is_ban_button_user(authorized_uid)
    assert perms.is_ban_button_user(SimpleNamespace(id=authorized_uid))

    async def go():
        # Unban without any bot permission level or Discord permission
        it, guild = button_interaction(authorized_uid, rank_cfg={}, admin=False)
        card = fmt.user_banned(member(123, "raider"), member(9, "mod"), "raid")
        it.message = SimpleNamespace(embeds=[card])
        await BanLogButton(1, 123, True).callback(it)
        guild.unban.assert_awaited_once()
        edited = it.response.edit_message.await_args.kwargs["embed"]
        flipped = it.response.edit_message.await_args.kwargs["view"].children[0]
        assert flipped.item.label == "Reban" and flipped.item.custom_id == "banlog:1:123:0"
        assert detail(edited, "Status").startswith(f"Unbanned by <@{authorized_uid}> <t:")

        # Reban on the same card updates Status in place instead of duplicating fields
        it2, guild2 = button_interaction(authorized_uid, rank_cfg={}, admin=False)
        it2.message = SimpleNamespace(embeds=[edited])
        await BanLogButton(1, 123, False).callback(it2)
        guild2.ban.assert_awaited_once()
        edited2 = it2.response.edit_message.await_args.kwargs["embed"]
        flipped2 = it2.response.edit_message.await_args.kwargs["view"].children[0]
        assert flipped2.item.label == "Unban" and flipped2.item.custom_id == "banlog:1:123:1"
        assert [f.name for f in edited2.fields].count("Status") == 1
        assert detail(edited2, "Status").startswith(f"Rebanned by <@{authorized_uid}> <t:")
    asyncio.run(go())


@pytest.mark.parametrize("authorized_uid", [843909457616044092, 1062243262909390988])
def test_ban_button_exempt_users_work_when_uncached_and_respect_safety_guards(authorized_uid, monkeypatch):
    from core import perms

    async def go():
        # Uncached member resolved via fetch_member
        it, guild = button_interaction(authorized_uid, rank_cfg={}, admin=False)
        fetched = it.user
        guild.get_member = lambda uid: None
        guild.fetch_member = AsyncMock(return_value=fetched)
        it.user = SimpleNamespace(id=authorized_uid, name="clicker", mention=f"<@{authorized_uid}>")  # no guild attr
        await BanLogButton(1, 123, True).callback(it)
        guild.fetch_member.assert_awaited_once_with(authorized_uid)
        guild.unban.assert_awaited_once()

        # Cannot act on self
        self_it, self_guild = button_interaction(authorized_uid, rank_cfg={})
        await BanLogButton(1, authorized_uid, False).callback(self_it)
        assert "cannot ban or unban yourself" in self_it.response.send_message.await_args.args[0]
        self_guild.ban.assert_not_awaited()

        # Cannot reban server owner
        owner_it, owner_guild = button_interaction(authorized_uid, owner_id=555)
        await BanLogButton(1, 555, False).callback(owner_it)
        assert "server owner" in owner_it.response.send_message.await_args.args[0]
        owner_guild.ban.assert_not_awaited()

        # Cannot reban a protected person: one shared refusal, never the developer-protection path
        monkeypatch.setattr(perms, "WHITELISTED_PEOPLE", {777: "protected"})
        wl_it, wl_guild = button_interaction(authorized_uid)
        await BanLogButton(1, 777, False).callback(wl_it)
        assert "can't moderate this user" in wl_it.response.send_message.await_args.args[0]
        wl_guild.ban.assert_not_awaited()
    asyncio.run(go())


def test_structured_embeds_clean_handles_blockquotes_roles_invites_and_voice():
    # Clean handle on Bloxlink-style display names (no double parentheses)
    bloxlink = member(42, name="actualhandle", display="Gunnery Sergeant Actual (@RobloxUser)")
    join_card = fmt.member_joined(bloxlink)
    assert join_card.author.name == "actualhandle"
    assert "(" not in join_card.author.name

    # Blockquotes in deleted/edited messages are not double-quoted
    del_card = fmt.message_deleted(message(content="> quoted line\nnormal line"))
    assert detail(del_card, "Content") == "> quoted line\nnormal line"

    # Deduplicated space-separated role pills
    dup_roles = [role(10, "A"), role(20, "B"), role(10, "A")]
    assert fmt.role_pills(dup_roles) == "<@&10> <@&20>"

    # 30-day invite duration uses human days instead of 720h
    inv = SimpleNamespace(code="veil", channel=SimpleNamespace(mention="<#1>"), inviter=member(9, "mod"),
                          max_uses=0, max_age=2592000, guild=SimpleNamespace(icon=None, name="S"), uses=0, temporary=False)
    assert detail(fmt.invite_created(inv), "Limits") == "Unlimited uses • Expires in 30 days"

    # Leading status emojis stripped cleanly without corrupting opening Markdown
    assert fmt.strip_lead_emoji("❌ Failed to ban") == "Failed to ban"
    assert fmt.strip_lead_emoji("⚠️ Partial update") == "Partial update"
    assert fmt.strip_lead_emoji("🔒 Locked channel") == "Locked channel"
    assert fmt.strip_lead_emoji("**refederation.** is already banned") == "**refederation.** is already banned"
    assert fmt.strip_lead_emoji("❌ **refederation.** is already banned") == "**refederation.** is already banned"
    failed_card = fmt.command_used(cmd_ctx(), "Developer", "Built-in", error="**refederation.** is already banned")
    assert detail(failed_card, "Error") == "**refederation.** is already banned"


def test_voice_listener_posts_structured_embeds_instead_of_editing_feed():
    async def go():
        vc_log = text_channel(1, "voice-logs")
        guild = make_guild([vc_log])
        cog, _ = make_cog({"voice": 1})
        m = member(7, "ham")
        m.guild = guild
        ch1 = SimpleNamespace(id=10, mention="<#10>", name="Lobby", members=[m])
        ch2 = SimpleNamespace(id=11, mention="<#11>", name="Squad", members=[m])
        s = lambda ch, mute=False, deaf=False: SimpleNamespace(channel=ch, mute=mute, deaf=deaf)  # noqa: E731

        await cog.on_voice_state_update(m, s(None), s(ch1))
        await cog.on_voice_state_update(m, s(ch1), s(ch2))
        await cog.on_voice_state_update(m, s(ch2), s(None))

        assert vc_log.send.await_count == 3
        titles = [call.kwargs["embed"].title for call in vc_log.send.await_args_list]
        assert titles == ["Voice Joined", "Voice Moved", "Voice Left"]
    asyncio.run(go())


def test_legacy_saved_ids_and_veil_logs_channels_deliver_without_approved_routes(caplog):
    """Existing servers with saved channel IDs (no approved_routes) and VEIL LOGS channels keep logging."""
    async def go():
        cat_veil = SimpleNamespace(id=50, name="VEIL LOGS")
        ch_join = text_channel(101, "join-logs")
        ch_cmd = text_channel(102, "command-logs")
        ch_msg = text_channel(103, "message-logs")
        ch_mem = text_channel(104, "member-logs")
        ch_mod = text_channel(105, "mod-logs")
        for ch in (ch_join, ch_cmd, ch_msg, ch_mem, ch_mod):
            ch.category = cat_veil
            ch.category_id = 50
        guild = make_guild([ch_join, ch_cmd, ch_msg, ch_mem, ch_mod])
        # Saved config without approved_routes + auto-detected #message-logs / #member-logs
        cog, _ = make_cog({"joinleave": 101, "commands": 102, "bans": 105})

        m = member(7, "alice")
        m.guild = guild
        await cog.on_member_join(m)
        assert ch_join.send.await_count == 1
        assert ch_join.send.await_args.kwargs["embed"].title == "Member Joined"

        del_msg = message(content="secretdeleted", author=m, channel=SimpleNamespace(id=30, mention="<#30>", name="chat"))
        del_msg.guild = guild
        await cog.on_message_delete(del_msg)
        assert ch_msg.send.await_count == 1
        assert ch_msg.send.await_args.kwargs["embed"].title == "Message Deleted"

        ctx = cmd_ctx(",ping --secret-arg-do-not-print")
        ctx.guild = guild
        ctx.author = m
        ctx.command = SimpleNamespace(qualified_name="ping")
        with caplog.at_level("INFO", logger="veil.logs"):
            await cog.on_command_completion(ctx)
        assert ch_cmd.send.await_count == 1
        assert ch_cmd.send.await_args.kwargs["embed"].title == "Command Executed"
        assert "Command ,ping" in caplog.text
        assert "secret-arg-do-not-print" not in caplog.text
    asyncio.run(go())


def test_console_command_outcomes_have_real_levels_and_safe_failure_classes(caplog):
    import logging

    async def go():
        _, cog, ctx = _command_setup()
        ctx.message.content = ",ban private-target-and-reason"
        with caplog.at_level(logging.INFO, logger="veil.logs"):
            await cog.on_command_completion(ctx)
            for failure in (UserError("private-detail-not-for-host-summary"),
                            commands.MissingPermissions(["manage_guild"]), ValueError("private-unexpected-detail")):
                await cog.on_command_error(ctx, commands.CommandInvokeError(failure))
        lines = [r for r in caplog.records if r.name == "veil.logs" and r.getMessage().startswith("Command ")]
        assert [r.levelno for r in lines] == [logging.INFO, logging.WARNING, logging.WARNING, logging.ERROR]
        assert "status=ok" in lines[0].getMessage()
        assert "cause=UserError" in lines[1].getMessage()
        assert "cause=MissingPermissions" in lines[2].getMessage()
        assert "cause=ValueError" in lines[3].getMessage()
        text = "\n".join(r.getMessage() for r in lines)
        assert "private-target-and-reason" not in text
        assert "private-detail-not-for-host-summary" not in text and "private-unexpected-detail" not in text
    asyncio.run(go())


def test_host_denial_codes_are_allowlisted_and_never_include_arbitrary_text(caplog):
    import logging

    async def go():
        _, cog, ctx = _command_setup()
        with caplog.at_level(logging.WARNING, logger='veil.logs'):
            await cog.on_command_error(ctx, UserError('private explanation', code='actor_role_hierarchy'))
            await cog.on_command_error(ctx, UserError('private explanation', code='secret-not-a-code'))
        text = '\n'.join(r.getMessage() for r in caplog.records if r.name == 'veil.logs')
        assert 'denial=actor_role_hierarchy' in text
        assert 'private explanation' not in text
        assert 'secret-not-a-code' not in text
    asyncio.run(go())
