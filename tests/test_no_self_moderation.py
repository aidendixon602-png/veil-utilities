"""Moderation protects self, the server owner, developers and the bot, including commands that take
a plain user ID (ban by ID, the network bans), which used to skip the member-only hierarchy check."""
import asyncio
import contextlib
from copy import deepcopy
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest

from cogs.devtools import DevTools
from cogs.moderation import Moderation
from core import perms
from core.utils import UserError, check_target

AUTHOR, OWNER, BOT, DEV, OTHER = 100, 200, 300, 400, 500


def make_ctx(author=AUTHOR, owner=OWNER, guilds=()):
    db = SimpleNamespace(execute=AsyncMock(), fetchone=AsyncMock(return_value=None))
    bot = SimpleNamespace(user=SimpleNamespace(id=BOT), owner_ids=set(), owner_id=None, db=db, guilds=list(guilds),
                          is_owner=AsyncMock(return_value=True))
    guild = MagicMock()
    guild.id, guild.owner_id, guild.me = 1, owner, SimpleNamespace(id=BOT)
    guild.ban = AsyncMock()
    guild.fetch_ban = AsyncMock(return_value=object())
    prompt = SimpleNamespace(edit=AsyncMock(), delete=AsyncMock())
    ctx = SimpleNamespace(author=SimpleNamespace(id=author), guild=guild, bot=bot,
                          confirm=AsyncMock(return_value=True), neutral=AsyncMock(), approve=AsyncMock(),
                          send=AsyncMock(return_value=prompt), warn=AsyncMock(return_value=prompt), prompt=prompt)
    return ctx


@pytest.fixture(autouse=True)
def a_developer(monkeypatch):
    monkeypatch.setattr(perms, "BOT_DEVELOPERS", [DEV])


@pytest.mark.parametrize("target, words", [
    (AUTHOR, "yourself"), (OWNER, "the server owner"), (DEV, "a bot developer"), (BOT, "myself")])
def test_protected_targets_are_refused_by_id(target, words):
    with pytest.raises(UserError, match=words):
        check_target(make_ctx(), discord.Object(target), "ban")


def test_anyone_else_is_fine():
    check_target(make_ctx(), discord.Object(OTHER), "ban")


def test_the_owner_cant_moderate_themselves_either():
    with pytest.raises(UserError, match="yourself"):
        check_target(make_ctx(author=OWNER), discord.Object(OWNER), "ban")


@pytest.mark.parametrize("target", [AUTHOR, OWNER, DEV, BOT])
def test_ban_by_user_id_never_reaches_protected_people(target):
    ctx = make_ctx()
    cog = Moderation.__new__(Moderation)
    cog.bot = ctx.bot
    user = SimpleNamespace(id=target, mention=f"<@{target}>")
    with pytest.raises(UserError):
        asyncio.run(Moderation.ban.callback(cog, ctx, user))
    ctx.guild.ban.assert_not_called()


def server(gid, owner, banned=False):
    not_found = discord.NotFound(MagicMock(status=404), "Unknown Ban")
    return SimpleNamespace(id=gid, name=f"server {gid}", owner_id=owner, ban=AsyncMock(),
                           fetch_ban=AsyncMock(return_value=object()) if banned else AsyncMock(side_effect=not_found))


@pytest.mark.parametrize("target", [AUTHOR, OWNER, DEV, BOT])
def test_network_bans_refuse_protected_people_and_record_nothing(target):
    guilds = [server(1, OWNER), server(2, OTHER)]
    ctx = make_ctx(guilds=guilds)
    tools = DevTools.__new__(DevTools)
    tools.bot = ctx.bot
    user = SimpleNamespace(id=target, mention=f"<@{target}>")
    with pytest.raises(UserError):
        asyncio.run(DevTools.genreban.callback(tools, ctx, user))
    ctx.bot.db.execute.assert_not_called()  # no hardban row, so nothing re-bans them later either
    assert not any(g.ban.called for g in guilds)
    ctx.warn.assert_not_called()  # refused before any prompt


class _Answer:
    """Stands in for the green Confirm / red Cancel prompt, already answered."""
    answer = True

    def __init__(self, *a, **k):
        self.value = None

    async def wait(self):
        self.value = _Answer.answer


def test_hb_alias_is_local_ban_and_not_network_ban():
    assert "hb" in Moderation.ban.aliases
    assert "hb" not in DevTools.genreban.aliases
    assert "unhb" in Moderation.unban.aliases
    assert "unhb" not in DevTools.ungenreban.aliases


def test_network_ban_skips_servers_the_target_owns():
    owned, other = server(7, OTHER), server(8, 999)
    ctx = make_ctx(guilds=[owned, other])
    tools = DevTools.__new__(DevTools)
    tools.bot = ctx.bot
    user = SimpleNamespace(id=OTHER, mention=f"<@{OTHER}>", name="raider")
    seen = []  # copy each state because the same embed is edited in place
    sent = []
    async def _capture_send(**k):
        sent.append(discord.Embed.from_dict(deepcopy(k["embed"].to_dict())))
        return ctx.prompt
    ctx.send = AsyncMock(side_effect=_capture_send)
    ctx.prompt.edit = AsyncMock(side_effect=lambda **k: seen.append(discord.Embed.from_dict(deepcopy(k["embed"].to_dict()))))
    with patch.dict(DevTools.genreban.callback.__globals__, {"DangerConfirm": _Answer, "WORKING_FOR": 0}):
        asyncio.run(DevTools.genreban.callback(tools, ctx, user))
    owned.ban.assert_not_called()
    other.ban.assert_awaited_once()
    assert other.ban.await_args.kwargs["reason"].startswith("genreban by ")  # the ban log credits who ran it
    ctx.warn.assert_not_called()  # confirmation is sent directly: no "Checking..." edit flash
    ctx.send.assert_awaited_once()
    preview = sent[0]
    working_card, done_card = seen
    assert preview.title == "Network ban"
    assert not preview.fields
    assert "Ban <@500> in **1 server**?" in preview.description
    assert "1 server skipped (target owns it)" in preview.description
    assert "only bot developers can lift it" in preview.description
    assert "Re-bans on rejoin or unban" in preview.description
    assert preview.footer.text == "Only you can confirm · 30s"
    working, done = working_card.description, done_card.description
    assert not working_card.fields
    assert working.startswith("Applying network ban to **raider** (`500`) across **1 server**")
    assert done == "**raider** (`500`) has been network-banned."
    done_fields = {f.name: f.value for f in done_card.fields}
    assert done_fields["Applied"] == "Banned in 1 server"
    assert done_fields["Skipped"] == "1 owned server"
    assert done_card.title == "Network Ban Recorded"
    assert "(s)" not in preview.description + working + done


def test_someone_already_genrebanned_is_not_banned_again():
    other = server(8, 999)
    ctx = make_ctx(guilds=[other])
    ctx.bot.db.fetchone = AsyncMock(return_value={"user_id": OTHER, "mod_id": 7, "reason": "raid", "at": 1_700_000_000})
    tools = DevTools.__new__(DevTools)
    tools.bot = ctx.bot
    with patch.dict(DevTools.genreban.callback.__globals__, {"DangerConfirm": _Answer, "WORKING_FOR": 0}):
        asyncio.run(DevTools.genreban.callback(tools, ctx, SimpleNamespace(id=OTHER, mention="x", name="raider")))
    other.ban.assert_not_called()
    ctx.bot.db.execute.assert_not_called()
    text = ctx.warn.await_args.args[0]
    assert text.startswith("**raider** (`500`) is already genrebanned (since <t:1700000000:R> by <@7>).")


@pytest.mark.parametrize("at, mod_id, details", [
    (1_700_000_000, 7, "since <t:1700000000:R> by <@7>"),
    (None, None, "since earlier"),
    (None, 7, "since earlier by <@7>"),
    (1_700_000_000, None, "since <t:1700000000:R>"),
])
def test_existing_network_ban_with_sqlite_row(at, mod_id, details):
    with sqlite3.connect(":memory:") as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT ? AS user_id, ? AS mod_id, ? AS at", (OTHER, mod_id, at)).fetchone()
    other = server(8, 999)
    ctx = make_ctx(guilds=[other])
    ctx.bot.db.fetchone.return_value = row
    tools = DevTools.__new__(DevTools)
    tools.bot = ctx.bot

    asyncio.run(DevTools.genreban.callback(tools, ctx, SimpleNamespace(id=OTHER, mention="x", name="raider")))

    ctx.warn.assert_awaited_once()
    assert f"already genrebanned ({details})." in ctx.warn.await_args.args[0]
    ctx.bot.db.execute.assert_not_called()
    other.ban.assert_not_called()


def test_servers_where_they_are_already_banned_are_skipped_not_repeated():
    banned_by_other_bot, fresh = server(8, 999, banned=True), server(9, 999)
    ctx = make_ctx(guilds=[banned_by_other_bot, fresh])
    tools = DevTools.__new__(DevTools)
    tools.bot = ctx.bot
    seen = []
    ctx.prompt.edit = AsyncMock(side_effect=lambda **k: seen.append(k["embed"]))
    with patch.dict(DevTools.genreban.callback.__globals__, {"DangerConfirm": _Answer, "WORKING_FOR": 0}):
        asyncio.run(DevTools.genreban.callback(tools, ctx, SimpleNamespace(id=OTHER, mention="x", name="raider")))
    banned_by_other_bot.ban.assert_not_called()
    fresh.ban.assert_awaited_once()
    done_fields = {f.name: f.value for f in seen[-1].fields}
    assert done_fields["Applied"] == "Banned in 1 server · Already banned in 1 server"


def test_rejoining_is_enforced_once_and_never_on_whitelisted_people():
    tools = DevTools.__new__(DevTools)
    tools.bot = SimpleNamespace(db=SimpleNamespace(fetchone=AsyncMock(return_value={"user_id": OTHER})))
    g = server(8, 999)
    asyncio.run(tools._enforce(g, OTHER, "they rejoined"))
    g.ban.assert_awaited_once()
    already = server(9, 999, banned=True)
    asyncio.run(tools._enforce(already, OTHER, "they were unbanned"))
    already.ban.assert_not_called()  # another bot re-banned them first: no second ban
    simi = server(10, 999)
    asyncio.run(tools._enforce(simi, 843909457616044092, "they rejoined"))
    simi.ban.assert_not_called()


def test_cancelling_a_network_ban_does_nothing():
    other = server(8, 999)
    ctx = make_ctx(guilds=[other])
    tools = DevTools.__new__(DevTools)
    tools.bot = ctx.bot
    _Answer.answer = False
    try:
        with patch.dict(DevTools.genreban.callback.__globals__, {"DangerConfirm": _Answer, "WORKING_FOR": 0}):
            asyncio.run(DevTools.genreban.callback(tools, ctx, SimpleNamespace(id=OTHER, mention="x", name="r")))
    finally:
        _Answer.answer = True
    other.ban.assert_not_called()
    ctx.bot.db.execute.assert_not_called()
    cancelled = ctx.prompt.edit.await_args.kwargs["embed"]
    assert cancelled.title == "Ban cancelled"
    assert cancelled.description == "No changes made for x."


def test_the_old_names_still_work():
    assert {"hardban", "reban", "globalban"} <= set(DevTools.genreban.aliases)
    assert "hb" not in DevTools.genreban.aliases
    assert "unhb" not in DevTools.ungenreban.aliases
    assert {"unhardban", "unreban", "globalunban"} <= set(DevTools.ungenreban.aliases)


def test_developer_tools_stay_developer_only():
    """A server owner or an Owner-level member must never reach eval, shell, gitpull, genreban..."""
    ctx = make_ctx(author=OWNER)
    tools = DevTools.__new__(DevTools)
    tools.bot = SimpleNamespace(is_owner=AsyncMock(return_value=False))
    with pytest.raises(Exception):
        asyncio.run(tools.cog_check(ctx))


def test_network_ban_of_someone_who_owns_every_server_is_refused():
    ctx = make_ctx(guilds=[server(7, OTHER)])
    tools = DevTools.__new__(DevTools)
    tools.bot = ctx.bot
    with pytest.raises(UserError, match="owns every server"):
        asyncio.run(DevTools.genreban.callback(tools, ctx, SimpleNamespace(id=OTHER, mention="x")))
    ctx.bot.db.execute.assert_not_called()


def test_removed_panel_commands_are_no_longer_registered():
    assert not hasattr(Moderation, "mod_panel")
    assert not hasattr(Moderation, "admin_panel")


def test_working_step_does_not_delay_result():
    """The progress state should end as soon as the network requests finish."""
    from cogs import devtools
    slept = []

    async def fake_sleep(seconds):
        slept.append(seconds)

    async def go():
        async with devtools._Working(contextlib.nullcontext()):
            pass
    with patch.object(devtools.asyncio, "sleep", fake_sleep):
        asyncio.run(go())
    assert not slept


def test_thesimisear_is_whitelisted_from_everything():
    from cogs.moderation import Moderation as Mod
    simi = 843909457616044092
    assert perms.is_whitelisted_person(simi) and perms.WHITELISTED_PEOPLE[simi] == "thesimisear"
    for actor in (AUTHOR, OWNER, DEV):  # not even the server owner or a developer
        with pytest.raises(UserError, match="can't moderate this user"):
            check_target(make_ctx(author=actor), discord.Object(simi), "ban")
    cog = Mod.__new__(Mod)
    cog.bot = SimpleNamespace(owner_ids=set(), owner_id=None)
    assert cog._is_role_authorized(SimpleNamespace(owner_id=1), SimpleNamespace(id=simi, roles=[]), {})


def test_antinuke_automod_and_anti_raid_leave_the_whitelisted_person_alone():
    from cogs.antinuke import Antinuke
    from cogs.automod import Automod
    simi = 843909457616044092
    an = Antinuke.__new__(Antinuke)
    an.bot = SimpleNamespace(user=SimpleNamespace(id=BOT), owner_ids=set(), owner_id=None,
                             db=SimpleNamespace(get_config=AsyncMock(return_value={"age": 30})))
    g = SimpleNamespace(id=1, owner_id=OWNER, get_member=lambda uid: None)
    assert asyncio.run(an._trusted(g, {}, simi))
    asyncio.run(Antinuke.on_member_join(an, SimpleNamespace(id=simi, bot=False, guild=g)))
    an.bot.db.get_config.assert_not_awaited()  # anti-raid never looked at them
    am = Automod.__new__(Automod)
    am.bot = SimpleNamespace(owner_ids=set(), owner_id=None)
    am.cfg = AsyncMock()
    author = MagicMock(spec=discord.Member)
    author.id, author.bot = simi, False
    asyncio.run(Automod.on_message(am, SimpleNamespace(guild=g, author=author, content="x")))
    am.cfg.assert_not_awaited()  # automod never looked at the message


def test_network_ban_confirmation_buttons_and_timeout_fail_closed():
    from core.utils import Colors, DangerConfirm

    class TimedOutConfirm(DangerConfirm):
        async def wait(self):
            return True

    async def run():
        other = server(8, 999)
        ctx = make_ctx(guilds=[other])
        tools = DevTools.__new__(DevTools)
        tools.bot = ctx.bot
        with patch.dict(DevTools.genreban.callback.__globals__, {"DangerConfirm": TimedOutConfirm}):
            await DevTools.genreban.callback(tools, ctx, SimpleNamespace(id=OTHER, mention="x", name="r"))
        view = ctx.send.await_args.kwargs["view"]
        assert [(button.label, button.style) for button in view.children] == [
            ("Confirm", discord.ButtonStyle.danger), ("Cancel", discord.ButtonStyle.secondary)]
        stranger = SimpleNamespace(user=SimpleNamespace(id=DEV), response=SimpleNamespace(send_message=AsyncMock()))
        assert not await view.interaction_check(stranger)
        stranger.response.send_message.assert_awaited_once()
        owner = SimpleNamespace(user=SimpleNamespace(id=AUTHOR), response=SimpleNamespace(defer=AsyncMock()))
        assert await view.interaction_check(owner)
        other.ban.assert_not_called()
        ctx.bot.db.execute.assert_not_called()
        assert ctx.prompt.edit.await_args.kwargs["view"] is None
        expired = ctx.prompt.edit.await_args.kwargs["embed"]
        assert expired.title == "Confirmation expired"
        assert expired.color.value == Colors.caution
        assert expired.description == "No changes made for x. Run the command again to retry."
        assert not expired.fields and expired.footer.text is None and expired.timestamp is not None
        assert ctx.command_log_outcome == "Network ban timed out · nothing changed"
        view.stop()

    asyncio.run(run())

def test_network_ban_still_requires_server_context():
    ctx = make_ctx(guilds=[server(8, 999)])
    ctx.guild = None
    tools = DevTools.__new__(DevTools)
    tools.bot = ctx.bot
    with pytest.raises(UserError, match="server"):
        asyncio.run(DevTools.genreban.callback(tools, ctx, SimpleNamespace(id=OTHER, mention="x", name="r")))
    ctx.bot.db.execute.assert_not_called()
    ctx.warn.assert_not_called()


@pytest.mark.parametrize("state", ["not_banned", "unknown"])
def test_network_ban_requires_no_existing_invoking_server_ban(state):
    target = server(8, 999)
    ctx = make_ctx(guilds=[target])
    ctx.guild.fetch_ban.side_effect = (discord.NotFound(MagicMock(status=404), "Unknown Ban")
                                       if state == "not_banned" else asyncio.TimeoutError())
    tools = DevTools.__new__(DevTools)
    tools.bot = ctx.bot
    with patch.dict(DevTools.genreban.callback.__globals__, {"DangerConfirm": _Answer, "WORKING_FOR": 0}):
        asyncio.run(DevTools.genreban.callback(tools, ctx, SimpleNamespace(id=OTHER, mention="x", name="r")))
    ctx.guild.fetch_ban.assert_not_awaited()
    target.ban.assert_awaited_once()
    ctx.bot.db.execute.assert_awaited_once()


def test_network_ban_records_actor_reason_and_time_after_verification():
    ctx = make_ctx(guilds=[server(8, 999)])
    tools = DevTools.__new__(DevTools)
    tools.bot = ctx.bot
    with patch.dict(DevTools.genreban.callback.__globals__, {"DangerConfirm": _Answer, "WORKING_FOR": 0}):
        asyncio.run(DevTools.genreban.callback(tools, ctx, SimpleNamespace(id=OTHER, mention="x", name="r"), reason="raid"))
    args = ctx.bot.db.execute.await_args.args
    assert "globalbans" in args[0]
    assert args[1:4] == (OTHER, AUTHOR, "raid")
    assert isinstance(args[4], (int, float))
    ctx.guild.fetch_ban.assert_not_awaited()


def test_network_ban_concurrent_record_is_not_overwritten_or_repeated():
    ctx = make_ctx(guilds=[server(8, 999)])
    ctx.bot.db.execute.return_value = SimpleNamespace(rowcount=0)
    tools = DevTools.__new__(DevTools)
    tools.bot = ctx.bot
    with patch.dict(DevTools.genreban.callback.__globals__, {"DangerConfirm": _Answer, "WORKING_FOR": 0}):
        asyncio.run(DevTools.genreban.callback(tools, ctx, SimpleNamespace(id=OTHER, mention="x", name="r")))
    assert "INSERT OR IGNORE" in ctx.bot.db.execute.await_args.args[0]
    ctx.bot.guilds[0].ban.assert_not_called()
    assert "Nothing was repeated" in ctx.prompt.edit.await_args.kwargs["embed"].description


def test_network_ban_skips_servers_where_existing_ban_status_is_unknown():
    unknown = server(8, 999)
    unknown.fetch_ban.side_effect = asyncio.TimeoutError()
    ctx = make_ctx(guilds=[unknown])
    tools = DevTools.__new__(DevTools)
    tools.bot = ctx.bot
    with patch.dict(DevTools.genreban.callback.__globals__, {"DangerConfirm": _Answer, "WORKING_FOR": 0}):
        asyncio.run(DevTools.genreban.callback(tools, ctx, SimpleNamespace(id=OTHER, mention="x", name="r")))
    unknown.ban.assert_not_called()
    result_fields = {f.name: f.value for f in ctx.prompt.edit.await_args.kwargs["embed"].fields}
    assert "Ban not confirmed in 1 server" in result_fields["Unconfirmed"]


def test_network_ban_enforcement_does_not_assume_unknown_status_is_unbanned():
    tools = DevTools.__new__(DevTools)
    tools.bot = SimpleNamespace(db=SimpleNamespace(fetchone=AsyncMock(return_value={"user_id": OTHER})))
    guild = server(8, 999)
    guild.fetch_ban.side_effect = asyncio.TimeoutError()
    asyncio.run(tools._enforce(guild, OTHER, "they rejoined"))
    guild.ban.assert_not_called()


def test_network_ban_preview_reason_is_bounded_and_escaped():
    ctx = make_ctx(guilds=[server(8, 999)])
    tools = DevTools.__new__(DevTools)
    tools.bot = ctx.bot
    edits = []
    sent = []
    async def _capture_send(**k):
        sent.append(deepcopy(k['embed'].to_dict()))
        return ctx.prompt
    ctx.send = AsyncMock(side_effect=_capture_send)
    ctx.prompt.edit = AsyncMock(side_effect=lambda **k: edits.append(deepcopy(k['embed'].to_dict())))
    _Answer.answer = False
    try:
        with patch.dict(DevTools.genreban.callback.__globals__, {'DangerConfirm': _Answer, 'WORKING_FOR': 0}):
            asyncio.run(DevTools.genreban.callback(
                tools, ctx, SimpleNamespace(id=OTHER, mention='x', name='**intruder**'), reason='*' * 5000))
    finally:
        _Answer.answer = True
    preview = discord.Embed.from_dict(sent[0])
    assert "Ban x in **1 server**?" in preview.description
    reason_line = next(line for line in preview.description.splitlines() if line.startswith("**Reason:**"))
    assert reason_line.startswith(r'**Reason:** \*') and len(reason_line) <= 320
    assert "Skipped" not in preview.description
    assert ctx.command_log_outcome == 'Network ban cancelled · nothing changed'
    assert edits[-1]['title'] == 'Ban cancelled' and not edits[-1].get('fields')
    ctx.bot.db.execute.assert_not_awaited()


def test_network_ban_partial_status_and_log_report_unknown_results():
    known, unknown = server(8, 999), server(9, 999)
    unknown.fetch_ban.side_effect = asyncio.TimeoutError()
    ctx = make_ctx(guilds=[known, unknown])
    tools = DevTools.__new__(DevTools)
    tools.bot = ctx.bot
    with patch.dict(DevTools.genreban.callback.__globals__, {'DangerConfirm': _Answer, 'WORKING_FOR': 0}):
        asyncio.run(DevTools.genreban.callback(tools, ctx, SimpleNamespace(id=OTHER, mention='x', name='r')))
    result = ctx.prompt.edit.await_args.kwargs['embed']
    assert result.title == 'Network Ban · Partial'
    result_fields = {f.name: f.value for f in result.fields}
    assert 'Ban not confirmed in 1 server' in result_fields['Unconfirmed']
    assert '1 banned' in ctx.command_log_outcome and '1 not confirmed' in ctx.command_log_outcome
    assert ctx.command_log_warning
    known.ban.assert_awaited_once()
    unknown.ban.assert_not_awaited()


def test_network_ban_rechecks_protected_target_after_confirmation():
    ctx = make_ctx(guilds=[server(8, 999)])
    tools = DevTools.__new__(DevTools)
    tools.bot = ctx.bot
    class ChangesOwner(_Answer):
        async def wait(self):
            ctx.guild.owner_id = OTHER
            self.value = True
    with patch.dict(DevTools.genreban.callback.__globals__, {'DangerConfirm': ChangesOwner, 'WORKING_FOR': 0}):
        asyncio.run(DevTools.genreban.callback(tools, ctx, SimpleNamespace(id=OTHER, mention='x', name='r')))
    ctx.bot.db.execute.assert_not_awaited()
    ctx.bot.guilds[0].ban.assert_not_awaited()
    assert 'target became protected' in ctx.prompt.edit.await_args.kwargs['embed'].description.lower()


def test_network_ban_rechecks_developer_access_after_confirmation():
    ctx = make_ctx(guilds=[server(8, 999)])
    ctx.bot.is_owner.return_value = False
    tools = DevTools.__new__(DevTools)
    tools.bot = ctx.bot
    with patch.dict(DevTools.genreban.callback.__globals__, {'DangerConfirm': _Answer, 'WORKING_FOR': 0}):
        asyncio.run(DevTools.genreban.callback(tools, ctx, SimpleNamespace(id=OTHER, mention='x', name='r')))
    ctx.bot.db.execute.assert_not_awaited()
    ctx.bot.guilds[0].ban.assert_not_awaited()
    assert 'access could not be verified' in ctx.prompt.edit.await_args.kwargs['embed'].description.lower()


def test_network_ban_uses_only_still_joined_previewed_servers():
    gone, remains, added = server(7, 999), server(8, 999), server(9, 999)
    ctx = make_ctx(guilds=[gone, remains])
    tools = DevTools.__new__(DevTools)
    tools.bot = ctx.bot
    class ChangedGuilds(_Answer):
        async def wait(self):
            ctx.bot.guilds = [remains, added]
            self.value = True
    with patch.dict(DevTools.genreban.callback.__globals__, {'DangerConfirm': ChangedGuilds, 'WORKING_FOR': 0}):
        asyncio.run(DevTools.genreban.callback(tools, ctx, SimpleNamespace(id=OTHER, mention='x', name='r')))
    gone.ban.assert_not_awaited()
    added.ban.assert_not_awaited()
    remains.ban.assert_awaited_once()
    result_fields = {f.name: f.value for f in ctx.prompt.edit.await_args.kwargs['embed'].fields}
    assert 'no longer joined' in result_fields['Skipped']


def test_ungenreban_processing_and_result_card_with_permission_failure():
    ok_guild = server(8, 999)
    ok_guild.unban = AsyncMock()
    denied_guild = server(9, 999)
    denied_guild.name = "Ministry Of Admissions"
    denied_guild.unban = AsyncMock(side_effect=discord.Forbidden(MagicMock(status=403), "Missing Permissions"))
    ctx = make_ctx(guilds=[ok_guild, denied_guild])
    ctx.clean_prefix = ","
    ctx.invoked_with = "ungenreban"
    ctx.bot.db.fetchone = AsyncMock(return_value={"user_id": OTHER, "mod_id": AUTHOR, "reason": "raid", "at": 1_700_000_000})
    ctx.bot.db.get_config = AsyncMock(return_value={"users": {str(AUTHOR): "coowner"}})
    tools = DevTools.__new__(DevTools)
    tools.bot = ctx.bot
    seen = []
    ctx.prompt.edit = AsyncMock(side_effect=lambda **k: seen.append(discord.Embed.from_dict(deepcopy(k["embed"].to_dict()))))
    target = SimpleNamespace(id=OTHER, mention=f"<@{OTHER}>", name="NKHX123")
    with patch.dict(DevTools.ungenreban.callback.__globals__, {"DangerConfirm": _Answer, "WORKING_FOR": 0}):
        asyncio.run(DevTools.ungenreban.callback(tools, ctx, target))
    assert len(seen) == 2
    processing_card, result_card = seen
    assert processing_card.description == "Processing..."
    assert result_card.description == f"Ungenrebanned <@{OTHER}>"
    fields = {f.name: f.value for f in result_card.fields}
    assert fields["Failed (1)"] == "Ministry Of Admissions (missing permissions)"
    assert result_card.footer.text.startswith(",ungenreban · ")
    assert result_card.timestamp is not None


def test_global_ban_list_is_applied_when_veil_joins_a_new_server():
    g = server(8, 999)
    tools = DevTools.__new__(DevTools)
    tools.bot = SimpleNamespace(
        db=SimpleNamespace(fetchall=AsyncMock(return_value=[{"user_id": OTHER}])),
        is_authorized=lambda gid: True,
        get_guild=lambda gid: g,
    )
    asyncio.run(DevTools.on_guild_join(tools, g))
    g.ban.assert_awaited_once()
    assert g.ban.await_args.args[0].id == OTHER
    assert "Genreban enforced" in g.ban.await_args.kwargs["reason"]


def test_join_enforcement_waits_for_authorization_and_skips_unapproved_servers():
    g = server(8, 999)
    db = SimpleNamespace(fetchall=AsyncMock(return_value=[{"user_id": OTHER}]))
    tools = DevTools.__new__(DevTools)
    tools.bot = SimpleNamespace(db=db, is_authorized=lambda gid: False,
                                get_cog=lambda name: SimpleNamespace(wait_for_pending_approval=AsyncMock(return_value=False)))
    asyncio.run(DevTools.on_guild_join(tools, g))
    g.ban.assert_not_awaited()
    db.fetchall.assert_not_awaited()


def test_startup_applies_global_bans_to_every_authorized_server_once():
    first, already, owned, unauthorized = server(8, 999), server(9, 999, banned=True), server(10, OTHER), server(11, 999)
    db = SimpleNamespace(fetchall=AsyncMock(return_value=[{"user_id": OTHER}, {"user_id": 843909457616044092}]))
    tools = DevTools.__new__(DevTools)
    tools.bot = SimpleNamespace(db=db, guilds=[first, already, owned, unauthorized],
                                is_authorized=lambda gid: gid != 11)
    asyncio.run(DevTools.on_ready(tools))
    first.ban.assert_awaited_once()
    assert first.ban.await_args.args[0].id == OTHER
    already.ban.assert_not_awaited()      # already banned by someone else
    owned.ban.assert_not_awaited()        # can't ban the server's owner
    unauthorized.ban.assert_not_awaited()
    db.fetchall.reset_mock()
    asyncio.run(DevTools.on_ready(tools))  # a reconnect must not repeat the sweep
    db.fetchall.assert_not_awaited()
