"""Read-only public Roblox API: fixed hosts, validated IDs, capped bodies, brief caching and 429 backoff.

Every endpoint here is a public, unauthenticated Roblox web API. No `.ROBLOSECURITY` cookie, Open Cloud
key or other credential is ever sent, and nothing in this module writes to Roblox. URLs are built from
the constants below plus a validated numeric ID or a URL-encoded username, so a caller cannot point the
bot at another host.

Group role *changes* live in `core/dashboard_roblox_roles.py` and use a separately configured Open Cloud
key; this module is deliberately separate from that path.
"""
from __future__ import annotations

import asyncio
import json
import re
import time

import aiohttp

from core.net import TooLarge, read_capped
from core.utils import UserError

USERS = "https://users.roblox.com"
FRIENDS = "https://friends.roblox.com"
GROUPS = "https://groups.roblox.com"
GAMES = "https://games.roblox.com"
THUMBNAILS = "https://thumbnails.roblox.com"
ECONOMY = "https://economy.roblox.com"
BADGES = "https://badges.roblox.com"
APIS = "https://apis.roblox.com"

MAX_BODY = 512 * 1024
TIMEOUT = aiohttp.ClientTimeout(total=15)
CACHE_TTL = 60          # seconds a successful response stays reusable
CACHE_MAX = 256         # bounded: a busy server must not grow this without limit
CONCURRENCY = 4         # simultaneous Roblox requests per process
MIN_INTERVAL = 0.1      # spacing between requests, so a burst does not trip Roblox's limiter
RATE_LIMIT_COOLDOWN = 30

USERNAME = re.compile(r"[A-Za-z0-9_]{1,20}\Z")
_URL_ID = re.compile(r"roblox\.com/(?:[a-z]{2}/)?(users|games|catalog|groups|communities)/(\d+)", re.I)
MAX_ID = 2**63


def parse_id(value: str, *kinds: str, label: str = "ID") -> int:
    """A bare numeric ID, or the matching kind of roblox.com link. Anything else is a user error."""
    text = str(value or "").strip().strip("<>")
    if text.isdigit():
        number = int(text)
    else:
        match = _URL_ID.search(text)
        if not match or (kinds and match.group(1).lower() not in kinds):
            wanted = f"a numeric {label}" + (f" or a roblox.com/{kinds[0]}/… link" if kinds else "")
            raise UserError(f"Give me {wanted}")
        number = int(match.group(2))
    if not 0 < number < MAX_ID:
        raise UserError(f"That {label} is out of range")
    return number


def parse_username(value: str) -> str:
    """Roblox usernames are letters, digits and underscores. Reject anything else before it is sent."""
    name = str(value or "").strip().lstrip("@")
    if not USERNAME.fullmatch(name):
        raise UserError("That isn't a Roblox username — use letters, numbers and underscores (20 characters max)")
    return name


def profile_url(user_id: int) -> str:
    return f"https://www.roblox.com/users/{user_id}/profile"


class RobloxAPI:
    """One client per cog, sharing the bot's HTTP session.

    Responses are cached briefly and requests are paced, because Roblox rate-limits by IP and a single
    busy Discord server can otherwise exhaust the shared quota. A 429 puts the whole client on a short
    cooldown instead of retrying into the limiter.
    """

    def __init__(self, bot):
        self.bot = bot
        self._cache: dict[str, tuple[float, object]] = {}
        self._sem = asyncio.Semaphore(CONCURRENCY)
        self._pace_lock = asyncio.Lock()
        self._last_request = 0.0
        self._blocked_until = 0.0

    # ------------------------------------------------------------ HTTP
    def _cache_key(self, method: str, url: str, params, payload) -> str:
        return json.dumps([method, url, sorted((params or {}).items()), payload], sort_keys=True, default=str)

    def _cache_get(self, key: str, now: float):
        hit = self._cache.get(key)
        return hit[1] if hit and hit[0] > now else None

    def _cache_put(self, key: str, value) -> None:
        now = time.monotonic()
        if len(self._cache) >= CACHE_MAX:
            for stale in [k for k, (expiry, _) in self._cache.items() if expiry <= now]:
                del self._cache[stale]
            if len(self._cache) >= CACHE_MAX:  # nothing expired: drop the oldest entry
                self._cache.pop(next(iter(self._cache)))
        self._cache[key] = (now + CACHE_TTL, value)

    async def _pace(self) -> None:
        async with self._pace_lock:
            wait = self._last_request + MIN_INTERVAL - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_request = time.monotonic()

    async def request(self, method: str, url: str, *, params=None, payload=None, cache: bool = True):
        now = time.monotonic()
        if now < self._blocked_until:
            raise UserError(f"Roblox is rate-limiting me — try again in {int(self._blocked_until - now) + 1}s")
        key = self._cache_key(method, url, params, payload)
        if cache:
            hit = self._cache_get(key, now)
            if hit is not None:
                return hit
        session = getattr(self.bot, "session", None)
        if session is None:
            raise UserError("The bot is still starting up — try again in a moment")

        async with self._sem:
            await self._pace()
            try:
                async with session.request(method, url, params=params, json=payload,
                                           timeout=TIMEOUT, allow_redirects=False) as response:
                    if response.status == 429:
                        self._blocked_until = time.monotonic() + RATE_LIMIT_COOLDOWN
                        raise UserError("Roblox is rate-limiting me, try again in a minute")
                    if response.status in (400, 404):
                        raise UserError("Roblox couldn't find that — check the name or ID")
                    if response.status >= 300:
                        # Redirects are off, so a 3xx means the endpoint moved: never follow it blindly.
                        raise UserError(f"Roblox returned an error ({response.status})")
                    body = await read_capped(response, MAX_BODY)
            except TooLarge:
                raise UserError("Roblox sent a response that was too large to read") from None
            except (aiohttp.ClientError, asyncio.TimeoutError):
                raise UserError("Roblox didn't respond, try again in a moment") from None

        try:
            data = json.loads(body)
        except (ValueError, UnicodeError):
            raise UserError("Roblox sent a response I couldn't read") from None
        if cache:
            self._cache_put(key, data)
        return data

    async def get(self, url: str, **params):
        return await self.request("GET", url, params=params or None)

    # ------------------------------------------------------------ users
    async def user_by_name(self, username: str) -> dict:
        name = parse_username(username)
        data = await self.request("POST", f"{USERS}/v1/usernames/users",
                                  payload={"usernames": [name], "excludeBannedUsers": False})
        rows = (data or {}).get("data") or []
        if not rows or not isinstance(rows[0], dict) or not rows[0].get("id"):
            raise UserError(f"No Roblox user named **{name}**")
        return rows[0]

    async def user(self, user_id: int) -> dict:
        data = await self.get(f"{USERS}/v1/users/{user_id}")
        if not isinstance(data, dict) or not data.get("id"):
            raise UserError(f"No Roblox user with ID `{user_id}`")
        return data

    async def search_users(self, keyword: str, limit: int = 10) -> list[dict]:
        keyword = str(keyword or "").strip()
        if not keyword:
            raise UserError("Give me something to search for")
        data = await self.get(f"{USERS}/v1/users/search", keyword=keyword[:100], limit=max(1, min(limit, 25)))
        return [u for u in (data or {}).get("data") or [] if isinstance(u, dict) and u.get("id")]

    async def username_history(self, user_id: int, limit: int = 25) -> list[str]:
        data = await self.get(f"{USERS}/v1/users/{user_id}/username-history",
                              limit=max(1, min(limit, 50)), sortOrder="Desc")
        return [r["name"] for r in (data or {}).get("data") or []
                if isinstance(r, dict) and isinstance(r.get("name"), str)]

    async def count(self, user_id: int, kind: str) -> int:
        """`friends`, `followers` or `followings` count. A private/hidden count reads as 0."""
        data = await self.get(f"{FRIENDS}/v1/users/{user_id}/{kind}/count")
        value = (data or {}).get("count", 0)
        return value if isinstance(value, int) and value >= 0 else 0

    async def friends(self, user_id: int) -> list[dict]:
        data = await self.get(f"{FRIENDS}/v1/users/{user_id}/friends")
        return [u for u in (data or {}).get("data") or [] if isinstance(u, dict) and u.get("id")]

    async def user_groups(self, user_id: int) -> list[dict]:
        data = await self.get(f"{GROUPS}/v2/users/{user_id}/groups/roles")
        return [r for r in (data or {}).get("data") or [] if isinstance(r, dict) and r.get("group")]

    async def user_games(self, user_id: int, limit: int = 10) -> list[dict]:
        data = await self.get(f"{GAMES}/v2/users/{user_id}/games", limit=max(1, min(limit, 50)))
        return [g for g in (data or {}).get("data") or [] if isinstance(g, dict) and g.get("id")]

    async def user_badges(self, user_id: int, limit: int = 15) -> list[dict]:
        data = await self.get(f"{BADGES}/v1/users/{user_id}/badges",
                              limit=max(1, min(limit, 50)), sortOrder="Desc")
        return [b for b in (data or {}).get("data") or [] if isinstance(b, dict) and b.get("id")]

    # ------------------------------------------------------------ thumbnails
    async def thumbnail(self, url: str, key: str, value: int, size: str, **extra) -> str | None:
        """Best effort: a missing or pending thumbnail must not fail the whole lookup."""
        try:
            data = await self.get(url, **{key: value}, size=size, format="Png", **extra)
        except UserError:
            return None
        rows = (data or {}).get("data") or []
        if rows and isinstance(rows[0], dict) and rows[0].get("state") == "Completed":
            image = rows[0].get("imageUrl")
            if isinstance(image, str) and image.startswith("https://"):
                return image
        return None

    async def avatar(self, user_id: int, size: str = "420x420", full_body: bool = False) -> str | None:
        kind = "avatar" if full_body else "avatar-headshot"
        return await self.thumbnail(f"{THUMBNAILS}/v1/users/{kind}", "userIds", user_id, size, isCircular="false")

    async def group_icon(self, group_id: int, size: str = "150x150") -> str | None:
        return await self.thumbnail(f"{THUMBNAILS}/v1/groups/icons", "groupIds", group_id, size)

    async def game_icon(self, universe_id: int, size: str = "512x512") -> str | None:
        return await self.thumbnail(f"{THUMBNAILS}/v1/games/icons", "universeIds", universe_id, size)

    async def asset_thumbnail(self, asset_id: int, size: str = "420x420") -> str | None:
        return await self.thumbnail(f"{THUMBNAILS}/v1/assets", "assetIds", asset_id, size)

    # ------------------------------------------------------------ groups
    async def group(self, group_id: int) -> dict:
        data = await self.get(f"{GROUPS}/v1/groups/{group_id}")
        if not isinstance(data, dict) or not data.get("id"):
            raise UserError(f"No Roblox group with ID `{group_id}`")
        return data

    async def group_roles(self, group_id: int) -> list[dict]:
        data = await self.get(f"{GROUPS}/v1/groups/{group_id}/roles")
        roles = [r for r in (data or {}).get("roles") or [] if isinstance(r, dict) and "rank" in r]
        return sorted(roles, key=lambda r: r.get("rank") or 0, reverse=True)

    async def rank_in_group(self, user_id: int, group_id: int) -> dict | None:
        for row in await self.user_groups(user_id):
            group = row.get("group") or {}
            if group.get("id") == group_id:
                return {"group": group, "role": row.get("role") or {}}
        return None

    # ------------------------------------------------------------ games and catalog
    async def game(self, universe_id: int) -> dict | None:
        data = await self.get(f"{GAMES}/v1/games", universeIds=universe_id)
        rows = (data or {}).get("data") or []
        return rows[0] if rows and isinstance(rows[0], dict) and rows[0].get("id") else None

    async def game_votes(self, universe_id: int) -> dict:
        """Best effort: vote counts are optional detail on a game card."""
        try:
            data = await self.get(f"{GAMES}/v1/games/votes", universeIds=universe_id)
        except UserError:
            return {}
        rows = (data or {}).get("data") or []
        return rows[0] if rows and isinstance(rows[0], dict) else {}

    async def game_favorites(self, universe_id: int) -> int:
        try:
            data = await self.get(f"{GAMES}/v1/games/{universe_id}/favorites/count")
        except UserError:
            return 0
        value = (data or {}).get("favoritesCount", 0)
        return value if isinstance(value, int) and value >= 0 else 0

    async def universe_from_place(self, place_id: int) -> int | None:
        try:
            data = await self.get(f"{APIS}/universes/v1/places/{place_id}/universe")
        except UserError:
            return None
        value = (data or {}).get("universeId")
        return value if isinstance(value, int) and value > 0 else None

    async def resolve_game(self, place_or_universe: int) -> dict:
        """Roblox links carry a place ID; the games API wants a universe ID. Accept either."""
        game = await self.game(place_or_universe)
        if game:
            return game
        universe_id = await self.universe_from_place(place_or_universe)
        if universe_id:
            game = await self.game(universe_id)
            if game:
                return game
        raise UserError(f"No Roblox game found for `{place_or_universe}` — use the ID from its roblox.com/games/… link")

    async def asset(self, asset_id: int) -> dict:
        data = await self.get(f"{ECONOMY}/v2/assets/{asset_id}/details")
        if not isinstance(data, dict) or not data.get("AssetId"):
            raise UserError(f"No Roblox catalog item with ID `{asset_id}`")
        return data
