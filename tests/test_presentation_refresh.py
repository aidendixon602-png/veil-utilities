"""Presentation refresh must not hide grants, alter inputs, or weaken interactive ownership."""
import asyncio
from copy import deepcopy
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands

from cogs.permissions import Permissions
from core.bot import Veil
from core.utils import Context, Paginator, chunk_embeds
from discord.ext.commands.view import StringView


def test_permission_assignment_pages_show_every_saved_entry_and_clear_scope():
    async def run():
        config = {"users": {str(i): "helper" for i in range(100, 115)},
                  "roles": {"77": "admin", "78": "moderator"}}
        db = SimpleNamespace(get_config=AsyncMock(return_value=config), set_config_committed=AsyncMock())
        cog = Permissions(SimpleNamespace(db=db))
        ctx = SimpleNamespace(guild=SimpleNamespace(id=1), paginate=AsyncMock())
        await Permissions.up_list.callback(cog, ctx)
        pages = ctx.paginate.await_args.args[0]
        assert len(pages) == 3
        text = "\n".join(page.description for page in pages)
        assert text.count("Automatic access and fake permissions are not shown") == 3
        assert "<@&77> — **Admin** · role" in text and "<@&78> — **Moderator** · role" in text
        for i in range(100, 115):
            assert text.count(f"<@{i}>") == 1
        assert all(page.footer.text == "15 members · 2 roles" for page in pages)
        assert all(len(page.description) <= 4096 for page in pages)
        db.set_config_committed.assert_not_awaited()
    asyncio.run(run())


def test_permission_assignment_empty_and_role_only_states():
    async def run():
        config = {"users": {"20": "helper"}, "roles": {}}
        db = SimpleNamespace(get_config=AsyncMock(return_value=config))
        cog = Permissions(SimpleNamespace(db=db))
        ctx = SimpleNamespace(guild=SimpleNamespace(id=1), paginate=AsyncMock())
        await Permissions.up_roles.callback(cog, ctx)
        page = ctx.paginate.await_args.args[0][0]
        assert "No direct assignments yet" in page.description
        assert "<@20>" not in page.description
        assert page.footer.text == "0 members · 0 roles"
    asyncio.run(run())


def test_shared_numbered_lists_and_pagination_copy_and_update():
    async def run():
        pages = chunk_embeds("List", ["first", "second", "third"], per_page=2)
        assert pages[0].description == "`01` · first\n`02` · second"
        assert pages[1].description == "`03` · third"
        pages[0].set_footer(text="Existing", icon_url="https://example.com/icon.png")
        bot = Veil()
        message = MagicMock()
        message.to_reference.return_value = "ref"
        ctx = Context(message=message, bot=bot, view=StringView(""), prefix=",")
        ctx.send = AsyncMock(return_value=MagicMock())
        await ctx.paginate(pages)
        view = ctx.send.await_args.kwargs["view"]
        assert isinstance(view, Paginator)
        assert pages[0].footer.text == "Existing"  # input is reusable
        assert view.embeds[0].footer.text == "Existing · Page 1/2"
        assert view.embeds[0].footer.icon_url == "https://example.com/icon.png"
        assert view.page_indicator.disabled and view.page_indicator.label == "1 / 2"
        it = SimpleNamespace(response=SimpleNamespace(edit_message=AsyncMock()))
        await view._go(it, 1)
        assert view.page_indicator.label == "2 / 2"
        assert it.response.edit_message.await_args.kwargs["embed"].description == pages[1].description
        await view._go(it, 2)
        assert view.page_indicator.label == "1 / 2"  # navigation wraps as before
        view.stop()
    asyncio.run(run())


def test_paginator_still_restricts_interactions():
    async def run():
        view = Paginator(1, [discord.Embed(description="a"), discord.Embed(description="b")])
        it = SimpleNamespace(user=SimpleNamespace(id=2), client=SimpleNamespace(is_owner=AsyncMock(return_value=False)),
                             response=SimpleNamespace(send_message=AsyncMock()))
        assert not await view.interaction_check(it)
        assert it.response.send_message.await_args.kwargs["ephemeral"] is True
        it.user.id = 1
        assert await view.interaction_check(it)
        view.stop()
    asyncio.run(run())


def test_permission_commands_keep_their_authorization_checks():
    for command in (Permissions.up_list, Permissions.up_roles):
        assert "uperm: admin" in command.callback.__veil_perms__
        assert any("can_view_assignments" in check.__qualname__ for check in command.checks)
    for command in (Permissions.up_add, Permissions.up_remove, Permissions.up_remove_deleted):
        assert "administrator" in command.callback.__veil_perms__


def test_fake_permissions_list_keeps_all_roles_across_pages():
    from cogs.settings import Settings

    async def run():
        fake = {str(i): ["ban_members", "kick_members"] for i in range(100, 112)}
        db = SimpleNamespace(get_config=AsyncMock(return_value=fake), set_config=AsyncMock())
        cog = Settings.__new__(Settings)
        cog.bot = SimpleNamespace(db=db)
        ctx = SimpleNamespace(guild=SimpleNamespace(id=1), paginate=AsyncMock(), warn=AsyncMock(), clean_prefix=",")
        await Settings.fp_list.callback(cog, ctx)
        pages = ctx.paginate.await_args.args[0]
        assert len(pages) == 3
        content = "\n".join(page.description for page in pages)
        assert all(content.count(f"<@&{i}>") == 1 for i in range(100, 112))
        assert all("Bot-only" in page.description and page.footer.text == "12 roles" for page in pages)
        assert content.count("`ban_members`") == 12
        db.set_config.assert_not_awaited()
    asyncio.run(run())


def test_up_check_surfaces_level_key_source_and_fake_permissions():
    async def run():
        store = {
            "permlevels": {"users": {"20": "admin"}, "roles": {"55": "moderator"}, "overrides": {}},
            "fakeperms": {"55": ["ban_members", "manage_roles"]},
        }
        db = SimpleNamespace(get_config=AsyncMock(side_effect=lambda gid, mod, default=None: store.get(mod, default or {})),
                             set_config_committed=AsyncMock())
        bot = SimpleNamespace(db=db, owner_ids=set(), is_owner=AsyncMock(return_value=False))
        cog = Permissions(bot)
        role = MagicMock(spec=discord.Role)
        role.id, role.name, role.mention = 55, "Staff", "<@&55>"
        member = MagicMock(spec=discord.Member)
        member.id, member.mention, member.roles = 20, "<@20>", [role]
        ctx = SimpleNamespace(guild=SimpleNamespace(id=1, owner_id=10), author=member, neutral=AsyncMock())

        await Permissions.up_check.callback(cog, ctx, role)
        role_msg = ctx.neutral.await_args.args[0]
        assert "**Moderator**" in role_msg
        assert "Fake permissions: `ban_members` · `manage_roles`" in role_msg

        ctx.neutral.reset_mock()
        await Permissions.up_check.callback(cog, ctx, member)
        member_msg = ctx.neutral.await_args.args[0]
        assert "**Admin**" in member_msg
        assert "Source: Permissions attached to user" in member_msg
        assert "Fake permissions: `ban_members` · `manage_roles`" in member_msg
    asyncio.run(run())


def test_botperms_uses_grouped_house_card_and_lists_missing_chips():
    async def run():
        bot = SimpleNamespace(user=SimpleNamespace(name="Veil Utilities",
                                                   display_avatar=SimpleNamespace(url="https://cdn.example/v.png")))
        cog = Permissions(bot)
        gp = discord.Permissions(manage_roles=True, kick_members=True, ban_members=True)
        cp = discord.Permissions(manage_messages=True, embed_links=True)
        me = SimpleNamespace(guild_permissions=gp, top_role=SimpleNamespace(mention="<@&9>", position=4))
        ctx = SimpleNamespace(guild=SimpleNamespace(name="Test Server", me=me, roles=[1, 2, 3, 4, 5]),
                              channel=SimpleNamespace(permissions_for=lambda _: cp),
                              clean_prefix=",", send=AsyncMock())
        await Permissions.cmd_botperms.callback(cog, ctx)
        embed = ctx.send.await_args.kwargs["embed"]
        assert embed.title == "Bot permissions"
        assert "**Server & security**" in embed.description
        assert "**Moderation**" in embed.description
        assert "**This channel**" in embed.description
        assert "Missing:" in embed.description and "`manage_guild`" in embed.description
        assert "`✓` `ban_members`" in embed.description and "`✗` `manage_guild`" in embed.description
    asyncio.run(run())


def _security_card_config():
    from cogs.antinuke import DEFAULT, PRESETS

    cfg = deepcopy(DEFAULT)
    cfg["enabled"] = True
    cfg["modules"] = {key: {**value, "on": value.get("on", True)} for key, value in PRESETS["default"].items()}
    return cfg


def test_security_status_uses_the_first_reference_layout_and_real_saved_values():
    from cogs.antinuke import ANTINUKE_RULES
    from core.antinukepanel import status_embed
    from core.utils import Colors, DANGEROUS_PERMS

    cfg = _security_card_config()
    cfg["modules"]["ban"].update(threshold=9, window=90, punishment="kick", command=False)
    cfg["modules"]["botadd"]["threshold"] = 99  # effective instant rules still display one
    cfg["modules"]["permissions"]["punishment"] = "ban"  # its effective action remains strip
    cfg["whitelist"], cfg["whitelist_roles"], cfg["admins"] = [110, 220], [330], [440]
    before = deepcopy(cfg)
    embed = status_embed(cfg, ".")
    text = embed.description
    assert embed.title == "Antinuke Status"
    assert text.startswith("Antinuke is currently **enabled**.\n\n**Rules**\n")
    assert embed.color.value == Colors.success
    offsets = [text.index(f"`{rule['name']}`") for rule in ANTINUKE_RULES[:12]]
    assert offsets == sorted(offsets)
    assert "`Ban` - **9 in 90s → kick** `[revert]` `[commands off]`" in text
    assert "`Bot Add` - **1 in 60s → ban**" in text
    assert "`Role Invite` - **10 in 60s → strip**" in text  # never copy the sample's threshold
    assert "→ strip** `[revert, user]`" in text
    assert f"({', '.join(DANGEROUS_PERMS)})" in text
    assert [field.name for field in embed.fields] == ["Whitelisted"]
    assert embed.fields[0].value == "<@110> <@220> <@&330>"
    assert "<@440>" not in embed.fields[0].value  # trusted admins are a separate setting
    assert not embed.author.name and not embed.thumbnail.url
    assert "Profile:" not in text and "Members & Bots" not in text and "Additional Rules" not in text
    assert ".an <action> <count> <punishment> <timeframe>" in embed.footer.text
    assert ".an whitelist/unwhitelist <user/role>" in embed.footer.text
    assert ".an panel" in embed.footer.text
    assert cfg == before


def test_security_status_reports_disabled_rules_and_empty_whitelist_without_enabling_anything():
    from cogs.antinuke import DEFAULT
    from core.antinukepanel import status_embed
    from core.utils import Colors

    cfg = deepcopy(DEFAULT)
    before = deepcopy(cfg)
    embed = status_embed(cfg, "!")
    assert "currently **disabled**" in embed.description
    assert embed.description.count(" - **off**") == 12
    assert embed.color.value == Colors.neutral
    assert embed.fields[0].name == "Whitelisted" and embed.fields[0].value == "None"
    assert "!an on/off" in embed.footer.text
    assert cfg == before


def test_security_status_does_not_hide_enabled_additional_rules():
    from core.antinukepanel import status_embed

    cfg = _security_card_config()
    cfg["modules"]["memberroles"].update(on=True, threshold=7, window=300, punishment="kick")
    before = deepcopy(cfg)
    text = status_embed(cfg, ",").description
    assert "**Additional Rules**\n`Member Roles` - **7 in 300s → kick** `[revert]`" in text
    assert "`Channel Edit`" not in text and "`Member Prune`" not in text
    assert cfg == before


def test_security_status_large_whitelist_and_long_rules_remain_within_discord_limits():
    from core.antinukepanel import status_embed

    cfg = _security_card_config()
    for mod in cfg["modules"].values():
        mod.update(on=True, threshold=100, window=86400, punishment="strip", command=False)
    cfg["whitelist"] = list(range(100000000000000000, 100000000000000100))
    cfg["whitelist_roles"] = list(range(200000000000000000, 200000000000000100))
    before = deepcopy(cfg)
    embed = status_embed(cfg, "!!")
    whitelist = embed.fields[0].value
    shown = re.findall(r"<@&?\d+>", whitelist)
    assert shown and all(len(mention) >= 21 for mention in shown)
    assert f"(+{200 - len(shown)} more; see whitelist)" in whitelist
    assert len(whitelist) <= 1024
    assert len(embed.description) <= 4096 and len(embed.footer.text) <= 2048 and len(embed) <= 6000
    assert embed.description.count("[commands off]") == 17
    assert cfg == before


def test_security_status_routes_are_button_free_and_existing_editor_remains_explicit():
    from cogs.antinuke import Antinuke
    from core.antinukepanel import AntinukePanel

    async def run():
        cfg = _security_card_config()
        before = deepcopy(cfg)
        bot = commands.Bot(command_prefix=",", intents=discord.Intents.none(), owner_ids={30})
        bot.db = SimpleNamespace(get_config=AsyncMock(return_value=cfg), set_config_committed=AsyncMock())
        cog = Antinuke(bot)
        await bot.add_cog(cog)
        ctx = SimpleNamespace(bot=bot, guild=SimpleNamespace(id=1, owner_id=10, get_member=lambda uid: None),
                              author=SimpleNamespace(id=10), clean_prefix="!!", send=AsyncMock())
        view = None
        try:
            assert bot.get_command("an config") is bot.get_command("an status")
            assert bot.get_command("an settings") is bot.get_command("an status")
            assert bot.get_command("an panel") is not bot.get_command("an status")
            for name in ("an", "an status", "an config", "an settings"):
                ctx.command = bot.get_command(name)
                assert await ctx.command.can_run(ctx)
                ctx.send.reset_mock()
                await ctx.command.callback(cog, ctx)
                sent = ctx.send.await_args.kwargs
                assert sent["embed"].title == "Antinuke Status" and "view" not in sent
                assert sent["allowed_mentions"].to_dict() == discord.AllowedMentions.none().to_dict()
                assert "!!an " in sent["embed"].footer.text
            ctx.command = bot.get_command("an panel")
            assert await ctx.command.can_run(ctx)
            ctx.send.reset_mock()
            await ctx.command.callback(cog, ctx)
            view = ctx.send.await_args.kwargs["view"]
            assert isinstance(view, AntinukePanel)
            assert any(isinstance(child, discord.ui.Select) for child in view.children)
            assert any(getattr(child, "label", None) == "Advanced" for child in view.children)
            assert cfg == before
            bot.db.set_config_committed.assert_not_awaited()
        finally:
            if view is not None:
                view.stop()
            await bot.close()

    asyncio.run(run())


def test_security_status_and_editor_keep_existing_access_gate_and_overlap_notice():
    from cogs.antinuke import Antinuke, OVERLAP_NOTE
    from core.utils import UserError

    async def run():
        bot = SimpleNamespace(owner_ids={30}, owner_id=None, is_owner=AsyncMock(return_value=False),
                              db=SimpleNamespace(get_config=AsyncMock(return_value=_security_card_config())))
        cog = Antinuke(bot)
        guild = SimpleNamespace(id=1, owner_id=10, get_member=lambda uid: object())
        for command in (Antinuke.antinuke, Antinuke.an_status, Antinuke.an_panel):
            ctx = SimpleNamespace(command=command, bot=bot, guild=guild,
                                  author=SimpleNamespace(id=777777, guild_permissions=discord.Permissions.all()))
            with pytest.raises(UserError):
                await cog.cog_check(ctx)
            for uid in (10, 30):
                ctx.author.id = uid
                assert await cog.cog_check(ctx)
            ctx.guild = None
            with pytest.raises(commands.NoPrivateMessage):
                await cog.cog_check(ctx)
        embed = await cog.build_status_embed(guild.id, "!", guild)
        assert OVERLAP_NOTE in embed.description
        assert embed.title == "Antinuke Status"

    asyncio.run(run())
