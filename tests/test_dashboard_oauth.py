"""Exercise the real Discord OAuth exchange without external requests or real credentials."""
import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlsplit

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from core.config import Settings
from core.dashboard import DashboardServer, SESSION_COOKIE, STATE_COOKIE
from core import dashboard_oauth
from core.dashboard_oauth import OAuthFailure
from test_dashboard_security import BOT_OWNER, GUILD_OWNER, make_bot, run


class Response:
    def __init__(self, status=200, payload=None):
        self.status = status
        self.json = AsyncMock(return_value=payload)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass


def exchange_server(token_response=None, user_response=None, *, proxy=None, proxy_var="DISCORD_PROXY"):
    bot = make_bot()
    bot.application_id = 123
    settings = Settings.from_env({"DISCORD_CLIENT_SECRET": "private-client-secret",
                                  "DASHBOARD_URL": "https://veil.example.com", "DASHBOARD_SECRET": "x" * 40,
                                  proxy_var: proxy or ""})
    server = DashboardServer.from_settings(bot, settings)
    http = SimpleNamespace(
        post=Mock(return_value=token_response or Response(payload={"access_token": "private-access-token"})),
        get=Mock(return_value=user_response or Response(payload={"id": str(BOT_OWNER), "username": "developer"})),
    )
    server._client = lambda: http
    return server, http


@pytest.mark.parametrize("proxy_var", ["DISCORD_PROXY", "HTTPS_PROXY", "HTTP_PROXY"])
def test_exchange_uses_the_bot_host_discord_proxy_for_both_requests(proxy_var):
    proxy = "http://private-user:private-password@proxy.example:8080"
    server, http = exchange_server(proxy=proxy, proxy_var=proxy_var)
    me = asyncio.run(server._fetch_discord_user("private-login-code"))
    assert me["id"] == str(BOT_OWNER)
    for call in (http.post.call_args, http.get.call_args):
        assert call.kwargs["proxy"] == proxy
        assert call.kwargs["allow_redirects"] is False
        assert call.kwargs["timeout"].total == 15
    assert http.post.call_args.kwargs["data"] == {
        "grant_type": "authorization_code", "client_id": "123", "client_secret": "private-client-secret",
        "code": "private-login-code", "redirect_uri": "https://veil.example.com/callback",
    }
    assert http.get.call_args.kwargs["headers"] == {"Authorization": "Bearer private-access-token"}


def test_oauth_client_keeps_the_live_discord_route_instead_of_the_general_session():
    async def scenario():
        bot = make_bot()
        # The live bot may have selected IPv6 after its IPv4 route was blocked.
        connector = aiohttp.TCPConnector()
        bot.http = SimpleNamespace(connector=connector)
        async with aiohttp.ClientSession(headers={"Authorization": "private-unrelated-header"}) as shared:
            bot.session = shared
            server = DashboardServer(bot)
            try:
                client = server._client()
                assert client is not shared and client.connector is connector
                assert not client.connector_owner and "Authorization" not in client.headers
                assert server._client() is client
            finally:
                await server.stop()
                assert not shared.closed and not connector.closed
                await connector.close()
            assert client.closed
    asyncio.run(scenario())


@pytest.mark.parametrize("stage,status,error,reason,hint", [
    ("token", 401, "invalid_client", "credentials", "DISCORD_CLIENT_SECRET"),
    ("token", 400, "invalid_client", "credentials", "same Discord application"),
    ("token", 401, None, "credentials", "OAuth2 Client Secret"),
    ("token", 400, "invalid_grant", "invalid_grant", "Start a new login"),
    ("token", 400, "invalid_request", "configuration", "DISCORD_CLIENT_ID"),
    ("token", 400, "invalid_scope", "configuration", "DASHBOARD_URL/callback"),
    ("token", 429, "invalid_client", "rate_limited", "shared hosting"),
    ("identity", 429, None, "rate_limited", "DISCORD_PROXY"),
    ("token", 403, None, "blocked", "bot host"),
    ("identity", 403, None, "blocked", "bot host"),
    ("token", 503, "invalid_client", "unavailable", "temporarily unavailable"),
    ("identity", 502, None, "unavailable", "temporarily unavailable"),
    ("identity", 401, None, "identity_rejected", "temporary sign-in token"),
    ("token", 400, "temporarily_unavailable", "unavailable", "temporarily unavailable"),
    ("token", 400, "private-error-code", "rejected", "OAuth2 Client Secret"),
    ("token", 400, {"private-error-code": "private-response-body"}, "rejected", "OAuth2 Client Secret"),
    ("identity", 418, ["private-error-code"], "rejected", "OAuth2 Client Secret"),
])
def test_http_failures_are_specific_and_never_retain_raw_discord_details(stage, status, error, reason, hint):
    response = Response(status, {"error": error, "error_description": "private-response-body"})
    server, http = exchange_server(**{f"{'token' if stage == 'token' else 'user'}_response": response})
    with pytest.raises(OAuthFailure) as caught:
        asyncio.run(server._fetch_discord_user("private-login-code"))
    failure = caught.value
    assert failure.stage == stage and failure.status == status and failure.reason == reason
    assert hint in failure.hint and f"HTTP {status}" in failure.diagnostic
    assert failure.error == (error if isinstance(error, str) and error in dashboard_oauth.OAUTH_ERRORS else None)
    for secret in ("private-response-body", "private-error-code", "private-client-secret", "private-access-token",
                   "private-login-code"):
        assert secret not in repr(failure) + str(vars(failure))
    http.post.assert_called_once()  # Never retry an authorization code.
    assert http.get.call_count == (0 if stage == "token" else 1)


@pytest.mark.parametrize("stage,payload", [
    ("token", None), ("token", []), ("token", {}), ("token", {"access_token": ""}),
    ("token", {"access_token": ["private-response-body"]}), ("token", {"access_token": "   "}),
    ("identity", None), ("identity", []), ("identity", {}), ("identity", {"id": "not-an-id"}),
    ("identity", {"id": "0"}), ("identity", {"id": "-1"}), ("identity", {"id": "１２３"}),
    ("identity", {"id": str(2**64)}), ("identity", {"id": "1" * 100}),
])
def test_malformed_success_responses_fail_closed(stage, payload):
    response = Response(200, payload)
    server, http = exchange_server(**{f"{'token' if stage == 'token' else 'user'}_response": response})
    with pytest.raises(OAuthFailure) as caught:
        asyncio.run(server._fetch_discord_user("private-login-code"))
    assert caught.value.reason == "invalid_response" and caught.value.stage == stage
    assert "private-response-body" not in str(caught.value)
    assert http.get.call_count == (0 if stage == "token" else 1)


@pytest.mark.parametrize("status,reason", [(200, "invalid_response"), (403, "blocked"), (429, "rate_limited")])
@pytest.mark.parametrize("error_type", [ValueError, aiohttp.ContentTypeError])
def test_non_json_responses_preserve_status_without_logging_html(status, reason, error_type):
    response = Response(status)
    if error_type is ValueError:
        response.json.side_effect = ValueError("private-response-body")
    else:
        response.json.side_effect = aiohttp.ContentTypeError(None, (), message="private-response-body")
    server, _ = exchange_server(token_response=response)
    with pytest.raises(OAuthFailure) as caught:
        asyncio.run(server._fetch_discord_user("private-login-code"))
    assert caught.value.reason == reason and caught.value.status == status
    assert "private-response-body" not in repr(caught.value)


@pytest.mark.parametrize("stage", ["token", "identity"])
@pytest.mark.parametrize("error,reason", [
    (asyncio.TimeoutError("private-network-error"), "timeout"),
    (aiohttp.ClientConnectionError("private-network-error"), "connection"),
    (aiohttp.ClientPayloadError("private-network-error"), "connection"),
    (aiohttp.ClientSSLError(None, OSError("private-network-error")), "tls"),
    (aiohttp.ClientHttpProxyError(None, (), status=407, message="private-network-error"), "proxy"),
])
def test_network_errors_name_the_stage_without_leaking_proxy_or_exception_details(stage, error, reason):
    server, http = exchange_server(proxy="http://private-user:private-password@proxy.example:8080")
    getattr(http, "post" if stage == "token" else "get").side_effect = error
    with pytest.raises(OAuthFailure) as caught:
        asyncio.run(server._fetch_discord_user("private-login-code"))
    failure = caught.value
    assert failure.stage == stage and failure.reason == reason
    assert failure.status is None
    for secret in ("private-network-error", "private-user", "private-password", "private-login-code"):
        assert secret not in repr(failure) + str(vars(failure))
    http.post.assert_called_once()
    assert http.get.call_count == (0 if stage == "token" else 1)


@pytest.mark.parametrize("reason", ["credentials", "invalid_grant", "rate_limited", "connection", "timeout"])
def test_callback_displays_safe_diagnostics_and_retry_starts_a_new_login(reason, caplog):
    # Other legacy tests disable logging globally; explicitly enable the logger under test.
    caplog.set_level(logging.WARNING, logger="veil.dashboard")
    server, _ = exchange_server()
    server._fetch_discord_user = AsyncMock(side_effect=OAuthFailure("token", reason, status=401,
                                                                  error="private-error-code"))
    async def scenario(client):
        login = await client.get("/login", allow_redirects=False)
        state_cookie = login.cookies[STATE_COOKIE].value
        state = server._unsign(state_cookie, "state")["s"]
        response = await client.get(f"/callback?code=private-login-code&state={state}",
                                    headers={"Cookie": f"{STATE_COOKIE}={state_cookie}"}, allow_redirects=False)
        text = await response.text()
        assert response.status == 502 and SESSION_COOKIE not in response.cookies
        assert response.headers["Referrer-Policy"] == "no-referrer"
        assert response.headers["Cache-Control"] == "no-store"
        assert reason in text and "HTTP 401" in text and 'href="/login">Try Discord login again' in text
        assert response.cookies[STATE_COOKIE]["max-age"] == "0"
        assert not server._sessions
        assert "private-error-code" not in text and "private-login-code" not in text
        # A refresh without the deleted state cookie cannot exchange the old code again.
        response = await client.get(f"/callback?code=private-login-code&state={state}", allow_redirects=False)
        assert response.status == 400
        server._fetch_discord_user.assert_awaited_once_with("private-login-code")
        retry = await client.get("/login", allow_redirects=False)
        new_state = parse_qs(urlsplit(retry.headers["Location"]).query)["state"][0]
        assert new_state != state
    run(server, scenario)
    assert f"reason={reason}" in caplog.text
    assert "private-error-code" not in caplog.text and "private-login-code" not in caplog.text


@pytest.mark.parametrize("outcome", ["success", "non_developer", "bad_secret", "identity_failure", "html_429", "redirect"])
def test_real_http_exchange_and_callback_with_fake_discord(monkeypatch, caplog, outcome):
    """Exercise form encoding, headers, parsing, state and developer checks together."""
    caplog.set_level(logging.INFO, logger="veil.dashboard")
    requests = []
    redirected = []

    async def token(request):
        form = await request.post()
        requests.append(("token", dict(form)))
        assert request.content_type == "application/x-www-form-urlencoded"
        assert "Authorization" not in request.headers
        if outcome == "bad_secret":
            return web.json_response({"error": "invalid_client", "error_description": "private-response-body"}, status=401)
        if outcome == "html_429":
            return web.Response(text="<h1>private-response-body</h1>", content_type="text/html", status=429)
        if outcome == "redirect":
            return web.Response(status=307, headers={"Location": "/unexpected"})
        return web.json_response({"access_token": "private-access-token", "token_type": "Bearer"})

    async def identity(request):
        requests.append(("identity", request.headers.get("Authorization")))
        if outcome == "identity_failure":
            return web.json_response({"message": "private-response-body"}, status=401)
        uid = GUILD_OWNER if outcome == "non_developer" else BOT_OWNER
        return web.json_response({"id": str(uid), "username": "developer"})

    async def unexpected(request):
        redirected.append(request)
        return web.Response(text="should not follow redirects")

    async def scenario():
        app = web.Application()
        app.router.add_post("/oauth2/token", token)
        app.router.add_get("/users/@me", identity)
        app.router.add_route("*", "/unexpected", unexpected)
        async with TestServer(app) as discord_server, aiohttp.ClientSession() as http:
            monkeypatch.setattr(dashboard_oauth, "DISCORD_API", str(discord_server.make_url("/")).rstrip("/"))
            bot = make_bot()
            bot.session = http
            server = DashboardServer(bot, client_id=123, client_secret="private-client-secret",
                                     public_url="https://veil.example.com", secret="x" * 40)
            try:
                async with TestClient(TestServer(server.app)) as client:
                    login = await client.get("/login", allow_redirects=False)
                    state_cookie = login.cookies[STATE_COOKIE].value
                    query = parse_qs(urlsplit(login.headers["Location"]).query)
                    assert query["scope"] == ["identify"]
                    assert query["redirect_uri"] == [server.redirect_uri]
                    response = await client.get(f"/callback?code=private-login-code&state={query['state'][0]}",
                                                headers={"Cookie": f"{STATE_COOKIE}={state_cookie}"}, allow_redirects=False)
                    text = await response.text()
                    if outcome == "success":
                        assert response.status == 302 and response.headers["Location"] == "/"
                        session = response.cookies[SESSION_COOKIE]
                        assert session["secure"] and session["httponly"] and session["samesite"] == "Lax"
                        user = server._unsign(session.value, "session")
                        assert user["uid"] == BOT_OWNER and user["local"] is False
                    elif outcome == "non_developer":
                        assert response.status == 403 and SESSION_COOKIE not in response.cookies
                    else:
                        assert response.status == 502 and SESSION_COOKIE not in response.cookies
                        expected = {"bad_secret": "invalid_client", "identity_failure": "identity_rejected",
                                    "html_429": "rate_limited", "redirect": "HTTP 307"}[outcome]
                        assert expected in text and expected in caplog.text
                        assert not server._sessions
                    for secret in ("private-client-secret", "private-access-token", "private-login-code", "private-response-body"):
                        assert secret not in text
                    assert not redirected
                    assert requests[0] == ("token", {
                        "grant_type": "authorization_code", "client_id": "123", "client_secret": "private-client-secret",
                        "code": "private-login-code", "redirect_uri": query["redirect_uri"][0],
                    })
                    if outcome in {"success", "non_developer", "identity_failure"}:
                        assert requests[1] == ("identity", "Bearer private-access-token")
                    else:
                        assert len(requests) == 1
            finally:
                await server.stop()
            assert not http.closed  # Dashboard shares the pool, but never closes the bot's session.
    asyncio.run(scenario())
    for secret in ("private-client-secret", "private-access-token", "private-login-code", "private-response-body"):
        assert secret not in caplog.text
