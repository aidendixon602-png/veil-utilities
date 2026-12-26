"""Read a Roblox member's profile text for link verification, through Open Cloud.

Roblox's public `users.roblox.com/v1/users/{id}` endpoint no longer returns a `description`, so `.roblox verify`
can't see the code there. Open Cloud's user resource returns the profile text (`about`) for any valid API key,
and needs no extra scope for it. This is the only place that sends the host's Open Cloud key for a *read* of
user profiles. Group role changes stay in `core/dashboard_roblox_roles.py`, and `core/roblox.py` still sends no
credentials.

Nothing here is cached: verification must see the profile as it is right now.
"""
from __future__ import annotations

import asyncio
import json
import logging

import aiohttp

from core.config import settings
from core.net import TooLarge, read_capped
from core.utils import UserError

log = logging.getLogger(__name__)

CLOUD_USERS = "https://apis.roblox.com/cloud/v2/users"
TIMEOUT = aiohttp.ClientTimeout(total=15)
MAX_BODY = 64 * 1024


def configured() -> bool:
    return bool(settings.roblox_open_cloud_api_key)


async def profile_text(session, user_id: int) -> tuple[str, str]:
    """(username, profile text). The text is '' when the member has none. Raises UserError with a specific reason."""
    key = settings.roblox_open_cloud_api_key
    if not key:
        raise UserError("Linking needs the bot's Open Cloud API key set on the host "
                        "(`ROBLOX_OPEN_CLOUD_API_KEY`), so I can read profile text")
    if session is None:
        raise UserError("The bot is still starting up — try again in a moment")
    url = f"{CLOUD_USERS}/{int(user_id)}"
    try:
        # The key goes in the header only: it is never put in the URL, a cache key, or a log line.
        async with session.get(url, headers={"x-api-key": key}, timeout=TIMEOUT, allow_redirects=False) as response:
            status = response.status
            if status == 429:
                raise UserError("Roblox is rate-limiting me, try again in a minute")
            if status in (401, 403):
                raise UserError(f"Roblox refused the bot's Open Cloud key ({status}) — check the key on the host")
            if status == 404:
                raise UserError("Roblox couldn't find that user")
            if status >= 300:
                raise UserError(f"Roblox returned an error ({status})")
            body = await read_capped(response, MAX_BODY)
    except TooLarge:
        raise UserError("Roblox sent a response that was too large to read") from None
    except (aiohttp.ClientError, asyncio.TimeoutError):
        raise UserError("Roblox didn't respond, try again in a moment") from None

    try:
        data = json.loads(body)
    except (ValueError, UnicodeError):
        raise UserError("Roblox sent a response I couldn't read") from None
    if not isinstance(data, dict):
        raise UserError("Roblox sent a response I couldn't read")
    about = data.get("about")
    name = data.get("name") if isinstance(data.get("name"), str) else ""
    # TEMP-VERIFY-DEBUG: shows what Roblox returned during the verify fix. Remove once confirmed live.
    log.info("TEMP-VERIFY-DEBUG url=%s status=%s has_about=%s about=%r", url, status, "about" in data, about)
    return name, about if isinstance(about, str) else ""
