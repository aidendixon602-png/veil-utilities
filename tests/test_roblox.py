"""Roblox integration: input validation, bounded/cached HTTP, read-only lookups and proof-based linking."""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

from cogs.roblox import LINK_TTL, Roblox
from core import roblox as api
from core.utils import UserError


def run(coro):
    return asyncio.run(coro)


class FakeResponse:
    def __init__(self, status=200, body=b'{}'):
        self.status = status
        self._body = body
        self.content = SimpleNamespace(iter_chunked=self._chunks)

    async def _chunks(self, size):
        for start in range(0, len(self._body), size):
            yield self._body[start:start + size]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeSession:
    """Records calls and replays queued responses, so no test touches the network."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls: list[tuple] = []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        return self.responses.pop(0) if self.responses else FakeResponse(200, b'{"data":[]}')


def client(*responses):
    session = FakeSession(*responses)
    return api.RobloxAPI(SimpleNamespace(session=session)), session


def make_ctx(guild_id=1, author_id=4):
    ctx = MagicMock()
    ctx.guild = SimpleNamespace(id=guild_id)
    ctx.author = SimpleNamespace(id=author_id, mention=f"<@{author_id}>")
    ctx.clean_prefix = "."
    for name in ("approve", "warn", "neutral", "paginate", "send"):
        setattr(ctx, name, AsyncMock())
    return ctx


def make_bot(store=None, row=None):
    bot = MagicMock()
    bot.db.get_config = AsyncMock(side_effect=lambda gid, module, default=None: (store or {}).get(module, {}))
    bot.db.set_config = AsyncMock()
    bot.db.fetchone = AsyncMock(return_value=row)
    bot.db.execute = AsyncMock(return_value=SimpleNamespace(rowcount=1))
    return bot


# ------------------------------------------------------------------ input validation
@pytest.mark.parametrize("value,expected", [
    ("156", 156),
    ("  156  ", 156),
    ("<https://www.roblox.com/users/156/profile>", 156),
    ("https://www.roblox.com/games/920587237/Adopt-Me", 920587237),
    ("https://www.roblox.com/communities/1234567/Some-Group", 1234567),
])
def test_parse_id_accepts_ids_and_links(value, expected):
    assert api.parse_id(value) == expected


@pytest.mark.parametrize("value", ["", "abc", "0", "-5", "1e9", str(2**63), "https://evil.example/users/1"])
def test_parse_id_rejects_junk_and_out_of_range(value):
    with pytest.raises(UserError):
        api.parse_id(value)


def test_parse_id_enforces_the_link_kind():
    assert api.parse_id("https://www.roblox.com/catalog/1029025/Hat", "catalog", label="item ID") == 1029025
    with pytest.raises(UserError):
        api.parse_id("https://www.roblox.com/games/1/X", "catalog", label="item ID")


@pytest.mark.parametrize("name", ["builderman", "Some_User2", "@builderman"])
def test_parse_username_accepts_real_usernames(name):
    assert api.parse_username(name) == name.lstrip("@")


@pytest.mark.parametrize("name", ["", "a b", "drop;table", "../etc", "x" * 21, "naïme", "a\nb"])
def test_parse_username_rejects_anything_that_is_not_a_username(name):
    with pytest.raises(UserError):
        api.parse_username(name)


# ------------------------------------------------------------------ HTTP behaviour
def test_request_reads_json_and_caches_repeated_lookups():
    async def go():
        client_, session = client(FakeResponse(200, b'{"id":156,"name":"builderman"}'))
        first = await client_.get(f"{api.USERS}/v1/users/156")
        second = await client_.get(f"{api.USERS}/v1/users/156")
        assert first == second == {"id": 156, "name": "builderman"}
        assert len(session.calls) == 1, "a repeated lookup inside the TTL must not re-hit Roblox"
        assert session.calls[0][2]["allow_redirects"] is False

    run(go())


def test_request_never_sends_credentials_and_targets_only_roblox_hosts():
    async def go():
        client_, session = client(FakeResponse(200, b'{"data":[{"id":1}]}'))
        await client_.user_by_name("builderman")
        method, url, kw = session.calls[0]
        assert method == "POST" and url.startswith("https://users.roblox.com/")
        assert kw["json"] == {"usernames": ["builderman"], "excludeBannedUsers": False}
        assert "headers" not in kw and "cookies" not in kw and "auth" not in kw

    run(go())


def test_rate_limit_puts_the_client_on_cooldown_instead_of_retrying():
    async def go():
        client_, session = client(FakeResponse(429, b'{}'))
        with pytest.raises(UserError, match="rate-limiting"):
            await client_.get(f"{api.USERS}/v1/users/1")
        assert len(session.calls) == 1
        with pytest.raises(UserError, match="rate-limiting"):
            await client_.get(f"{api.USERS}/v1/users/2")
        assert len(session.calls) == 1, "a cooldown must not send another request"

    run(go())


def test_oversized_response_is_refused():
    async def go():
        client_, _ = client(FakeResponse(200, b"x" * (api.MAX_BODY + 1)))
        with pytest.raises(UserError, match="too large"):
            await client_.get(f"{api.USERS}/v1/users/1")

    run(go())


@pytest.mark.parametrize("response,message", [
    (FakeResponse(404, b'{}'), "couldn't find"),
    (FakeResponse(500, b'{}'), "error \\(500\\)"),
    (FakeResponse(200, b'not json'), "couldn't read"),
])
def test_upstream_failures_become_user_errors(response, message):
    async def go():
        client_, _ = client(response)
        with pytest.raises(UserError, match=message):
            await client_.get(f"{api.USERS}/v1/users/1")

    run(go())


def test_network_failure_and_missing_session_are_user_errors():
    async def go():
        session = MagicMock()
        session.request.side_effect = aiohttp.ClientError()
        client_ = api.RobloxAPI(SimpleNamespace(session=session))
        with pytest.raises(UserError, match="didn't respond"):
            await client_.get(f"{api.USERS}/v1/users/1")
        with pytest.raises(UserError, match="starting up"):
            await api.RobloxAPI(SimpleNamespace(session=None)).get(f"{api.USERS}/v1/users/1")

    run(go())


def test_real_http_round_trip_over_a_local_server(monkeypatch):
    """Exercise aiohttp, the body cap and JSON parsing for real, against a throwaway local server."""
    from aiohttp import web

    async def go():
        seen = []

        async def handler(request):
            seen.append((request.method, request.path, dict(request.query)))
            if request.path.endswith("/users/156"):
                return web.json_response({"id": 156, "name": "builderman"})
            if request.path.endswith("/users/999"):
                return web.json_response({"errors": [{"message": "not found"}]}, status=404)
            return web.json_response({"data": []})

        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        monkeypatch.setattr(api, "USERS", f"http://127.0.0.1:{port}")
        try:
            async with aiohttp.ClientSession() as session:
                client_ = api.RobloxAPI(SimpleNamespace(session=session))
                assert (await client_.user(156))["name"] == "builderman"
                assert await client_.user(156) == {"id": 156, "name": "builderman"}
                assert len(seen) == 1, "the second call is served from cache"
                assert seen[0][0] == "GET" and seen[0][1] == "/v1/users/156"
                with pytest.raises(UserError, match="couldn't find"):
                    await client_.user(999)
        finally:
            await runner.cleanup()

    run(go())


def test_cache_is_bounded():
    async def go():
        client_, _ = client()
        for i in range(api.CACHE_MAX + 25):
            client_._cache_put(str(i), {"i": i})
        assert len(client_._cache) <= api.CACHE_MAX

    run(go())


def test_missing_user_and_pending_thumbnail_are_handled():
    async def go():
        client_, _ = client(FakeResponse(200, b'{"data":[]}'))
        with pytest.raises(UserError, match="No Roblox user named"):
            await client_.user_by_name("nobodyhere")

        client_, _ = client(FakeResponse(200, b'{"data":[{"state":"Pending","imageUrl":null}]}'))
        assert await client_.avatar(1) is None

        client_, _ = client(FakeResponse(200, b'{"data":[{"state":"Completed","imageUrl":"http://insecure/x"}]}'))
        assert await client_.avatar(1) is None, "only https thumbnail URLs are used"

    run(go())


def test_group_roles_are_sorted_by_rank_descending():
    async def go():
        body = b'{"roles":[{"name":"Guest","rank":0},{"name":"Owner","rank":255},{"name":"Member","rank":1}]}'
        client_, _ = client(FakeResponse(200, body))
        assert [r["rank"] for r in await client_.group_roles(7)] == [255, 1, 0]

    run(go())


def test_resolve_game_falls_back_from_place_id_to_universe_id():
    async def go():
        client_, session = client(
            FakeResponse(200, b'{"data":[]}'),                        # not a universe ID
            FakeResponse(200, b'{"universeId":13058}'),               # place -> universe
            FakeResponse(200, b'{"data":[{"id":13058,"name":"Adopt Me"}]}'),
        )
        assert (await client_.resolve_game(920587237))["id"] == 13058
        assert "universes/v1/places/920587237/universe" in session.calls[1][1]

    run(go())


def test_resolve_game_reports_an_unknown_id():
    async def go():
        client_, _ = client(FakeResponse(200, b'{"data":[]}'), FakeResponse(404, b'{}'))
        with pytest.raises(UserError, match="No Roblox game found"):
            await client_.resolve_game(1)

    run(go())


# ------------------------------------------------------------------ commands
def test_profile_command_reports_counts_and_id():
    async def go():
        cog = Roblox(make_bot())
        cog.api.user = AsyncMock(return_value={"id": 156, "name": "builderman", "displayName": "Builderman",
                                               "created": "2006-02-27T21:06:40.36Z", "description": "hi"})
        cog.api.user_by_name = AsyncMock(return_value={"id": 156, "name": "builderman"})
        cog.api.count = AsyncMock(side_effect=[10, 20, 30])
        cog.api.avatar = AsyncMock(return_value="https://tr.rbxcdn.com/x.png")
        ctx = make_ctx()
        await Roblox.roblox.callback(cog, ctx, "builderman")
        embed = ctx.send.await_args.kwargs["embed"]
        assert "builderman" in embed.title and "156" in embed.fields[0].value
        assert embed.thumbnail.url == "https://tr.rbxcdn.com/x.png"
        assert len(embed) <= 6000

    run(go())


def test_lookup_without_a_name_uses_the_linked_account():
    async def go():
        row = {"roblox_id": 156, "username": "builderman", "verified": 1, "code": None, "created_at": time.time()}
        cog = Roblox(make_bot(row=row))
        cog.api.user = AsyncMock(return_value={"id": 156, "name": "builderman", "displayName": "Builderman"})
        cog.api.count = AsyncMock(return_value=0)
        cog.api.avatar = AsyncMock(return_value=None)
        ctx = make_ctx()
        await Roblox.roblox.callback(cog, ctx, None)
        cog.api.user.assert_awaited_with(156)

    run(go())


def test_lookup_without_a_name_or_link_explains_how_to_link():
    async def go():
        cog = Roblox(make_bot(row=None))
        with pytest.raises(UserError, match="roblox link"):
            await Roblox.roblox.callback(cog, make_ctx(), None)

    run(go())


def test_group_command_uses_the_servers_configured_group():
    async def go():
        cog = Roblox(make_bot(store={"roblox": {"group_id": 1234567}}))
        cog.api.group = AsyncMock(return_value={"id": 1234567, "name": "Veil", "memberCount": 42,
                                                "publicEntryAllowed": True, "owner": {"id": 1, "username": "boss"}})
        cog.api.group_icon = AsyncMock(return_value=None)
        cog.api.group_roles = AsyncMock(return_value=[{"name": "Owner", "rank": 255}])
        ctx = make_ctx()
        await Roblox.roblox_group.callback(cog, ctx, None)
        cog.api.group.assert_awaited_with(1234567)
        assert "Veil" in ctx.send.await_args.kwargs["embed"].title

    run(go())


def test_group_card_survives_a_failed_roles_call():
    async def go():
        cog = Roblox(make_bot())
        cog.api.group = AsyncMock(return_value={"id": 7, "name": "Veil", "memberCount": 3})
        cog.api.group_icon = AsyncMock(return_value=None)
        cog.api.group_roles = AsyncMock(side_effect=UserError("Roblox didn't respond"))
        ctx = make_ctx()
        await Roblox.roblox_group.callback(cog, ctx, "7")
        fields = {f.name: f.value for f in ctx.send.await_args.kwargs["embed"].fields}
        assert fields["Roles"] == "Unavailable" and fields["Members"] == "3"

    run(go())


def test_group_command_falls_back_to_the_dashboard_group_id():
    async def go():
        cog = Roblox(make_bot(store={"roblox_group": {"group_id": 7654321}}))
        cog.api.group = AsyncMock(return_value={"id": 7654321, "name": "Dashboard group", "memberCount": 1})
        cog.api.group_icon = AsyncMock(return_value=None)
        cog.api.group_roles = AsyncMock(return_value=[])
        await Roblox.roblox_group.callback(cog, make_ctx(), None)
        cog.api.group.assert_awaited_with(7654321)

    run(go())


def test_group_command_without_any_group_asks_for_one():
    async def go():
        cog = Roblox(make_bot())
        with pytest.raises(UserError, match="setgroup"):
            await Roblox.roblox_group.callback(cog, make_ctx(), None)

    run(go())


def test_setgroup_validates_before_saving_and_can_clear():
    async def go():
        store = {"roblox": {}}

        async def get_config(gid, module, default=None):
            return store.setdefault(module, {})

        async def set_config(gid, module, data):
            store[module] = data

        bot = make_bot()
        bot.db.get_config = AsyncMock(side_effect=get_config)
        bot.db.set_config = AsyncMock(side_effect=set_config)
        cog = Roblox(bot)
        cog.api.group = AsyncMock(return_value={"id": 1234567, "name": "Veil"})
        ctx = make_ctx()

        await Roblox.roblox_setgroup.callback(cog, ctx, "1234567")
        assert store["roblox"]["group_id"] == 1234567

        await Roblox.roblox_setgroup.callback(cog, ctx, None)
        assert "group_id" not in store["roblox"]

        cog.api.group = AsyncMock(side_effect=UserError("Roblox couldn't find that"))
        with pytest.raises(UserError):
            await Roblox.roblox_setgroup.callback(cog, ctx, "999")
        assert "group_id" not in store["roblox"], "an unverified group ID must not be saved"

    run(go())


def test_rank_reports_a_member_and_rejects_a_non_member():
    async def go():
        cog = Roblox(make_bot())
        cog.api.user_by_name = AsyncMock(return_value={"id": 156, "name": "builderman"})
        cog.api.rank_in_group = AsyncMock(return_value={"group": {"name": "Veil", "memberCount": 9},
                                                        "role": {"name": "Owner", "rank": 255, "id": 5}})
        ctx = make_ctx()
        await Roblox.roblox_rank.callback(cog, ctx, "builderman", "1234567")
        embed = ctx.send.await_args.kwargs["embed"]
        assert "Owner" in embed.fields[0].value and embed.fields[1].value == "255"

        cog.api.rank_in_group = AsyncMock(return_value=None)
        with pytest.raises(UserError, match="isn't in Roblox group"):
            await Roblox.roblox_rank.callback(cog, ctx, "builderman", "1234567")

    run(go())


def test_game_card_tolerates_missing_votes_and_favorites():
    async def go():
        cog = Roblox(make_bot())
        cog.api.resolve_game = AsyncMock(return_value={"id": 13058, "rootPlaceId": 920587237, "name": "Adopt Me",
                                                       "playing": 100, "visits": 5000, "maxPlayers": 48,
                                                       "creator": {"name": "Uplift Games"}, "genre": "All"})
        cog.api.game_votes = AsyncMock(return_value={})
        cog.api.game_favorites = AsyncMock(return_value=0)
        cog.api.game_icon = AsyncMock(return_value=None)
        ctx = make_ctx()
        await Roblox.roblox_game.callback(cog, ctx, "920587237")
        embed = ctx.send.await_args.kwargs["embed"]
        assert embed.url == "https://www.roblox.com/games/920587237"
        assert "👍 0" in next(f.value for f in embed.fields if f.name == "Votes")

    run(go())


def test_item_card_shows_price_and_limited_state():
    async def go():
        cog = Roblox(make_bot())
        cog.api.asset = AsyncMock(return_value={"AssetId": 1029025, "Name": "Classic Hat", "PriceInRobux": 250,
                                                "Sales": 1234, "IsLimitedUnique": True, "IsForSale": True,
                                                "Creator": {"Name": "ROBLOX"}})
        cog.api.asset_thumbnail = AsyncMock(return_value=None)
        ctx = make_ctx()
        await Roblox.roblox_item.callback(cog, ctx, "1029025")
        fields = {f.name: f.value for f in ctx.send.await_args.kwargs["embed"].fields}
        assert fields["Price"] == "250 Robux" and fields["Limited"] == "Limited Unique"

    run(go())


def test_null_counts_from_roblox_render_as_zero_not_a_crash():
    async def go():
        cog = Roblox(make_bot())
        cog.api.resolve_game = AsyncMock(return_value={"id": 1, "name": "Hidden game", "playing": None,
                                                       "visits": None, "creator": {}})
        cog.api.game_votes = AsyncMock(return_value={"upVotes": None, "downVotes": None})
        cog.api.game_favorites = AsyncMock(return_value=0)
        cog.api.game_icon = AsyncMock(return_value=None)
        ctx = make_ctx()
        await Roblox.roblox_game.callback(cog, ctx, "1")
        fields = {f.name: f.value for f in ctx.send.await_args.kwargs["embed"].fields}
        assert fields["Playing"] == "0" and fields["Visits"] == "0" and fields["Votes"] == "👍 0 · 👎 0"

        cog.api.group = AsyncMock(return_value={"id": 7, "name": "G", "memberCount": None})
        cog.api.group_icon = AsyncMock(return_value=None)
        cog.api.group_roles = AsyncMock(return_value=[{"name": "Owner", "rank": 255, "memberCount": None}])
        ctx = make_ctx()
        await Roblox.roblox_group.callback(cog, ctx, "7")
        assert "0" in {f.name: f.value for f in ctx.send.await_args.kwargs["embed"].fields}["Members"]

    run(go())


def test_empty_lists_say_so_instead_of_sending_an_empty_embed():
    async def go():
        cog = Roblox(make_bot())
        cog.api.user_by_name = AsyncMock(return_value={"id": 1, "name": "someone"})
        cog.api.friends = AsyncMock(return_value=[])
        with pytest.raises(UserError, match="no friends"):
            await Roblox.roblox_friends.callback(cog, make_ctx(), "someone")
        cog.api.username_history = AsyncMock(return_value=[])
        with pytest.raises(UserError, match="never changed username"):
            await Roblox.roblox_history.callback(cog, make_ctx(), "someone")

    run(go())


def test_list_commands_paginate_and_stay_bounded():
    async def go():
        cog = Roblox(make_bot())
        cog.api.user_by_name = AsyncMock(return_value={"id": 1, "name": "someone"})
        cog.api.friends = AsyncMock(return_value=[{"id": i, "name": f"user{i}"} for i in range(500)])
        ctx = make_ctx()
        await Roblox.roblox_friends.callback(cog, ctx, "someone")
        pages = ctx.paginate.await_args.args[0]
        assert sum(len(p.description.splitlines()) for p in pages) == 100
        assert all(len(p) <= 6000 for p in pages)

    run(go())


# ------------------------------------------------------------------ linking
def test_link_stores_an_unverified_row_with_a_code():
    async def go():
        bot = make_bot()
        cog = Roblox(bot)
        cog.api.user_by_name = AsyncMock(return_value={"id": 156, "name": "builderman"})
        ctx = make_ctx()
        ctx.author.send = AsyncMock()
        await Roblox.roblox_link.callback(cog, ctx, "builderman")
        query, uid, rid, name, verified, code, created = bot.db.execute.await_args.args
        assert "INSERT OR REPLACE INTO roblox_links" in query
        assert (uid, rid, name, verified) == (ctx.author.id, 156, "builderman", 0)
        assert code.startswith("veil-") and len(code) == 13
        # the code goes to the member's DMs, never to the channel the command was typed in
        assert code in ctx.author.send.await_args.args[0]
        assert code not in ctx.approve.await_args.args[0]
        assert all(code not in str(c) for c in ctx.send.await_args_list)

    run(go())


def test_link_code_is_not_posted_in_the_channel_when_dms_are_closed():
    async def go():
        import discord
        bot = make_bot()
        cog = Roblox(bot)
        cog.api.user_by_name = AsyncMock(return_value={"id": 156, "name": "builderman"})
        ctx = make_ctx()
        ctx.author.send = AsyncMock(side_effect=discord.Forbidden(MagicMock(status=403, reason="Forbidden"), "closed"))
        await Roblox.roblox_link.callback(cog, ctx, "builderman")
        code = bot.db.execute.await_args.args[5]
        posted = " ".join(str(c) for c in ctx.approve.await_args_list + ctx.warn.await_args_list)
        assert code not in posted
        assert "couldn't DM you" in ctx.warn.await_args.args[0]
        ctx.approve.assert_not_awaited()

    run(go())


def test_verify_requires_the_code_in_the_profile_description():
    async def go():
        row = {"roblox_id": 156, "username": "builderman", "verified": 0, "code": "veil-deadbeef",
               "created_at": time.time()}
        bot = make_bot(row=row)
        cog = Roblox(bot)
        with patch("core.roblox_verify.profile_text", AsyncMock(return_value=("builderman", "nothing here"))):
            with pytest.raises(UserError, match="couldn't find"):
                await Roblox.roblox_verify.callback(cog, make_ctx())
        bot.db.execute.assert_not_awaited()

        with patch("core.roblox_verify.profile_text", AsyncMock(return_value=("builderman", "hi VEIL-DEADBEEF thanks"))):
            ctx = make_ctx()
            await Roblox.roblox_verify.callback(cog, ctx)
        assert bot.db.execute.await_args.args[4] == 1, "a matching code marks the link verified"
        assert bot.db.execute.await_args.args[5] is None, "the code is cleared after verification"
        assert "verified" in ctx.approve.await_args.args[0]

    run(go())


def test_verify_rejects_an_expired_code_and_reports_no_link():
    async def go():
        expired = {"roblox_id": 156, "username": "builderman", "verified": 0, "code": "veil-deadbeef",
                   "created_at": time.time() - LINK_TTL - 1}
        cog = Roblox(make_bot(row=expired))
        fetch = AsyncMock()
        with patch("core.roblox_verify.profile_text", fetch):
            with pytest.raises(UserError, match="expired"):
                await Roblox.roblox_verify.callback(cog, make_ctx())
        fetch.assert_not_awaited()

        cog = Roblox(make_bot(row=None))
        with pytest.raises(UserError, match="roblox link"):
            await Roblox.roblox_verify.callback(cog, make_ctx())

    run(go())


def test_verify_is_idempotent_for_an_already_verified_link():
    async def go():
        row = {"roblox_id": 156, "username": "builderman", "verified": 1, "code": None, "created_at": time.time()}
        bot = make_bot(row=row)
        cog = Roblox(bot)
        cog.api.user = AsyncMock()
        await Roblox.roblox_verify.callback(cog, make_ctx())
        cog.api.user.assert_not_awaited()
        bot.db.execute.assert_not_awaited()

    run(go())


def test_unlink_reports_when_there_was_nothing_linked():
    async def go():
        bot = make_bot()
        bot.db.execute = AsyncMock(return_value=SimpleNamespace(rowcount=0))
        ctx = make_ctx()
        await Roblox.roblox_unlink.callback(Roblox(bot), ctx)
        ctx.warn.assert_awaited_once()
        ctx.approve.assert_not_awaited()

    run(go())


def test_whois_shows_verification_state():
    async def go():
        row = {"roblox_id": 156, "username": "builderman", "verified": 0, "code": "veil-x", "created_at": time.time()}
        cog = Roblox(make_bot(row=row))
        ctx = make_ctx()
        await Roblox.roblox_whois.callback(cog, ctx, None)
        assert "not verified" in ctx.send.await_args.kwargs["embed"].description

    run(go())


# ------------------------------------------------------------------ wiring and permissions
def test_commands_are_registered_with_the_expected_gates():
    async def go():
        from core.bot import Veil
        bot = Veil()
        await bot.load_extension("cogs.roblox")
        await bot.load_extension("cogs.integrations")
        assert bot.get_command("roblox") is bot.get_command("rblx") is bot.get_command("rbx")
        assert bot.get_command("roblox group") is bot.get_command("roblox g")
        # The old single command moved out of Integrations without leaving a duplicate behind.
        assert bot.get_command("roblox").cog_name == "Roblox"
        assert "manage_guild" in getattr(bot.get_command("roblox setgroup").callback, "__veil_perms__", [])
        for name in ("roblox", "roblox group", "roblox game", "roblox item", "roblox rank"):
            assert "uperm: helper" in getattr(bot.get_command(name).callback, "__veil_perms__", []), name
        # Linking your own account is not a staff action.
        for name in ("roblox link", "roblox verify", "roblox unlink", "roblox whois"):
            assert not getattr(bot.get_command(name).callback, "__veil_perms__", []), name

    run(go())


def test_links_round_trip_through_a_real_sqlite_database():
    async def go():
        from core.db import Database

        db = Database(":memory:")
        await db.connect()
        try:
            await db.execute("INSERT OR REPLACE INTO roblox_links VALUES(?,?,?,?,?,?)",
                             4, 156, "builderman", 0, "veil-deadbeef", 1000.0)
            row = await db.fetchone("SELECT * FROM roblox_links WHERE user_id=?", 4)
            assert (row["roblox_id"], row["username"], row["verified"], row["code"]) == \
                (156, "builderman", 0, "veil-deadbeef")

            # Re-linking the same Discord account replaces the row rather than adding a second one.
            await db.execute("INSERT OR REPLACE INTO roblox_links VALUES(?,?,?,?,?,?)",
                             4, 156, "builderman", 1, None, 1000.0)
            assert len(await db.fetchall("SELECT * FROM roblox_links")) == 1
            verified = await db.fetchone("SELECT * FROM roblox_links WHERE user_id=?", 4)
            assert verified["verified"] == 1 and verified["code"] is None

            assert (await db.execute("DELETE FROM roblox_links WHERE user_id=?", 4)).rowcount == 1
            assert (await db.execute("DELETE FROM roblox_links WHERE user_id=?", 4)).rowcount == 0
        finally:
            await db.close()

    run(go())


def test_schema_defines_the_links_table_for_both_backends():
    from core.db import INTEGER_COLUMNS, POSTGRES_SCHEMA, TABLE_COLUMNS, _pg_statement

    assert TABLE_COLUMNS["roblox_links"] == (["user_id", "roblox_id", "username", "verified", "code", "created_at"],
                                             ["user_id"])
    assert "roblox_links" in POSTGRES_SCHEMA and "roblox_links" in INTEGER_COLUMNS
    statement, _ = _pg_statement("INSERT OR REPLACE INTO roblox_links VALUES(?,?,?,?,?,?)", (1, 2, "a", 0, "c", 3.0))
    assert statement.startswith("INSERT INTO roblox_links (")
    assert "ON CONFLICT (user_id) DO UPDATE SET" in statement
