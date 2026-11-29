"""Discord dashboard sign-in with bounded requests and secret-free diagnostics.

Only HTTP status, our stage/reason names and allowlisted OAuth error codes may leave
this module. Discord descriptions, response bodies and network exception messages can
contain credentials or one-time codes and must never be displayed or logged.
"""
from __future__ import annotations

import asyncio

import aiohttp

DISCORD_API = "https://discord.com/api/v10"
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=15)
OAUTH_ERRORS = frozenset({
    "invalid_client", "invalid_grant", "invalid_request", "unauthorized_client",
    "unsupported_grant_type", "invalid_scope", "access_denied", "server_error", "temporarily_unavailable",
})
_HINTS = {
    "credentials": (
        "Discord rejected the dashboard's OAuth credentials. On the bot host, set DISCORD_CLIENT_SECRET to the "
        "OAuth2 Client Secret from the same Discord application as DISCORD_TOKEN, then restart the bot. "
        "Do not use the bot token or DASHBOARD_SECRET as the client secret."
    ),
    "configuration": (
        "Discord rejected the login configuration. Verify the OAuth2 Client Secret, DISCORD_CLIENT_ID "
        "(or remove its override) and the exact DASHBOARD_URL/callback redirect in the same Discord application, "
        "then restart the bot."
    ),
    "invalid_grant": (
        "This Discord login code expired, was already used, or does not match the configured redirect. "
        "Start a new login with the button below. If this repeats, verify the exact DASHBOARD_URL/callback "
        "redirect and the application's OAuth2 settings in Discord."
    ),
    "rate_limited": (
        "Discord rate-limited sign-in requests from the bot host. Wait a few minutes before starting a new login. "
        "If this keeps happening on shared hosting, ask the host about its Discord connection or configure a "
        "trusted DISCORD_PROXY."
    ),
    "blocked": (
        "Discord refused the request from the bot host. Check the host's outbound HTTPS access to discord.com "
        "and the application's OAuth2 settings. A shared hosting IP or proxy may be blocked by Discord."
    ),
    "timeout": (
        "The bot host timed out contacting Discord. Check the hosting panel's network access to discord.com "
        "and any configured DISCORD_PROXY, then start a new login."
    ),
    "connection": (
        "The bot host could not connect to Discord. Check DNS, outbound HTTPS and any configured DISCORD_PROXY "
        "on the host (not your PC), then start a new login."
    ),
    "tls": (
        "The bot host could not verify Discord's HTTPS connection. Check the host's CA certificates, clock "
        "and proxy configuration. Do not disable TLS verification."
    ),
    "proxy": (
        "The configured Discord proxy rejected the connection. Check its address and credentials privately "
        "on the bot host, then restart the bot and start a new login."
    ),
    "unavailable": "Discord's login service is temporarily unavailable. Wait a moment and start a new login.",
    "identity_rejected": (
        "Discord rejected the temporary sign-in token. Start a new login. If this repeats, check the "
        "application's OAuth2 settings and the host's Discord connection."
    ),
    "invalid_response": (
        "Discord returned an unexpected sign-in response. Start a new login. If this repeats, check the "
        "hosting panel's Discord connectivity or proxy configuration."
    ),
    "rejected": (
        "Discord rejected this sign-in request. Check the bot host's OAuth2 Client Secret and the exact "
        "DASHBOARD_URL/callback redirect, then start a new login."
    ),
    "unexpected": (
        "Couldn't verify your Discord account. Start a new login. If it fails again, check the bot host's "
        "panel console for 'Dashboard login failed'."
    ),
}


class OAuthFailure(Exception):
    """Safe structured failure; never holds a raw response, code, token or exception."""

    def __init__(self, stage: str, reason: str, *, status: int | None = None, error=None):
        self.stage = stage if stage in {"token", "identity"} else "unknown"
        self.reason = reason if reason in _HINTS else "unexpected"
        self.status = status if type(status) is int and 100 <= status <= 599 else None
        self.error = error if isinstance(error, str) and error in OAUTH_ERRORS else None
        self.hint = _HINTS[self.reason]
        parts = [f"stage={self.stage}", f"reason={self.reason}"]
        if self.status is not None:
            parts.append(f"HTTP {self.status}")
        if self.error:
            parts.append(self.error)
        self.diagnostic = "; ".join(parts)
        super().__init__(self.diagnostic)


def _http_failure(stage: str, status: int, payload) -> OAuthFailure:
    error = payload.get("error") if isinstance(payload, dict) else None
    # Status takes precedence over a contradictory error body (e.g. a proxy's HTML 429).
    if status == 429:
        reason = "rate_limited"
    elif status >= 500:
        reason = "unavailable"
    elif stage == "token" and (error == "invalid_client" or status == 401):
        reason = "credentials"
    elif error == "invalid_grant":
        reason = "invalid_grant"
    elif isinstance(error, str) and error in {"invalid_request", "unauthorized_client", "unsupported_grant_type", "invalid_scope"}:
        reason = "configuration"
    elif status == 403:
        reason = "blocked"
    elif stage == "identity" and status == 401:
        reason = "identity_rejected"
    elif error in ("server_error", "temporarily_unavailable"):
        reason = "unavailable"
    else:
        reason = "rejected"
    return OAuthFailure(stage, reason, status=status, error=error)


async def _read_response(response: aiohttp.ClientResponse, stage: str) -> dict:
    try:
        payload = await response.json()
    except (aiohttp.ContentTypeError, ValueError):
        # Cloudflare/proxy error pages are often HTML rather than Discord JSON.
        payload = None
    if response.status != 200:
        raise _http_failure(stage, response.status, payload)
    if not isinstance(payload, dict):
        raise OAuthFailure(stage, "invalid_response", status=response.status)
    return payload


async def fetch_discord_user(
    http: aiohttp.ClientSession, *, client_id: str, client_secret: str,
    redirect_uri: str, code: str, proxy: str | None = None,
) -> dict:
    """Use the token once for identity. Never retry a one-time authorization code.

    Both requests must use the bot's Discord proxy when configured; ngrok only
    carries inbound browser traffic and cannot fix the host's outbound connection.
    Redirects are refused so credentials cannot be forwarded to another endpoint.
    """
    stage = "token"
    try:
        form = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
                "client_id": client_id, "client_secret": client_secret}
        async with http.post(f"{DISCORD_API}/oauth2/token", data=form, proxy=proxy,
                             timeout=REQUEST_TIMEOUT, allow_redirects=False) as response:
            payload = await _read_response(response, stage)
            token = payload.get("access_token")
            if not isinstance(token, str) or not token.strip():
                raise OAuthFailure(stage, "invalid_response", status=response.status)
        stage = "identity"
        async with http.get(f"{DISCORD_API}/users/@me", headers={"Authorization": f"Bearer {token}"}, proxy=proxy,
                            timeout=REQUEST_TIMEOUT, allow_redirects=False) as response:
            user = await _read_response(response, stage)
            uid = user.get("id")
            if (not isinstance(uid, str) or not uid.isascii() or not uid.isdigit() or
                    len(uid) > 20 or not 0 < int(uid) < 2**64):
                raise OAuthFailure(stage, "invalid_response", status=response.status)
            return user
    except asyncio.TimeoutError:
        raise OAuthFailure(stage, "timeout") from None
    except aiohttp.ClientSSLError:
        raise OAuthFailure(stage, "tls") from None
    except aiohttp.ClientHttpProxyError:
        raise OAuthFailure(stage, "proxy") from None
    except aiohttp.ClientError:
        raise OAuthFailure(stage, "connection") from None
