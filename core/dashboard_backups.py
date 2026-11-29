"""Server backups for the developer dashboard: save, download, delete, and restore what is missing.

A backup is a plain-data copy of a server's roles and channels (the same snapshots the antinuke keeps for 15 minutes,
kept until deleted). Restore is additive: it recreates roles and channels that no longer exist and never edits or
deletes anything. Messages, emoji, bans and bot settings are not part of a backup.
"""
from __future__ import annotations

import json
import logging
import re
import secrets
import time
from urllib.parse import urlencode

from aiohttp import web

from core import nukerestore
from core.dashboard import _esc

log = logging.getLogger("veil.dashboard")
MODULE, MAX_BACKUPS = "backups", 10
MAX_HOLDERS = nukerestore.MAX_MEMBERS_RESTORED
DONE = {"created": "Backup saved.", "deleted": "Backup deleted."}


def take_backup(guild) -> dict:
    roles = []
    for role in getattr(guild, "roles", None) or []:
        if role.is_default() or getattr(role, "managed", False):
            continue
        snap = nukerestore.snapshot_role(role)
        snap.pop("at", None)
        snap["holders"] = list(snap["holders"])[:MAX_HOLDERS]
        roles.append(snap)
    channels = []
    for channel in getattr(guild, "channels", None) or []:
        snap = nukerestore.snapshot_channel(channel)
        snap.pop("at", None)
        channels.append(snap)
    return {"id": secrets.token_hex(4), "at": time.time(), "guild_id": guild.id, "guild_name": str(guild.name),
            "roles": roles, "channels": channels}


async def _items(db, gid: int) -> list[dict]:
    data = await db.get_config(gid, MODULE, {})
    items = data.get("items") if isinstance(data, dict) else None
    return [b for b in items if isinstance(b, dict)] if isinstance(items, list) else []


async def _save(db, gid: int, items: list[dict]) -> None:
    await db.set_config_committed(gid, MODULE, {"items": items})


def missing(guild, backup: dict) -> tuple[list[dict], list[dict]]:
    role_names = {r.name for r in getattr(guild, "roles", None) or []}
    roles = [s for s in backup.get("roles", []) if guild.get_role(s["id"]) is None and s["name"] not in role_names]
    have = {(c.name, int(getattr(c.type, "value", c.type))) for c in getattr(guild, "channels", None) or []}
    channels = [s for s in backup.get("channels", [])
                if guild.get_channel(s["id"]) is None and (s["name"], s["type"]) not in have]
    return roles, channels


def _when(value) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(value)))
    except (TypeError, ValueError, OverflowError, OSError):
        return "Unknown"


async def backups_ui(server, user, guild, done: str | None = None) -> str:
    items = await _items(server.bot.db, guild.id)
    hidden = (f'<input type="hidden" name="csrf" value="{_esc(user["csrf"])}">'
              f'<input type="hidden" name="server" value="{guild.id}">')
    rows = ""
    for b in reversed(items):
        bid = str(b.get("id", ""))
        if not re.fullmatch(r"[0-9a-f]{8}", bid):
            continue
        rows += (f'<tr><td>{_esc(_when(b.get("at")))}</td><td>{len(b.get("roles", []))}</td><td>{len(b.get("channels", []))}</td><td>'
                 f'<a class="btn btn-plain" href="/control/backups/download?server={guild.id}&amp;backup={bid}">Download</a> '
                 f'<form class="inline" method="post" action="/control/backups/restore">{hidden}<input type="hidden" name="backup" value="{bid}">'
                 f'<label class="confirm-choice" style="margin:0 10px 0 6px"><input type="checkbox" name="confirm" value="yes"> Recreate missing</label>'
                 f'<button class="btn btn-plain" type="submit">Restore</button></form> '
                 f'<form class="inline" method="post" action="/control/backups/delete">{hidden}<input type="hidden" name="backup" value="{bid}">'
                 f'<button class="btn btn-plain" type="submit">Delete</button></form></td></tr>')
    notice = f'<div class="note ok">{_esc(DONE[done])}</div>' if done in DONE else ""
    table = (f'<div class="table-wrap"><table><thead><tr><th>Saved</th><th>Roles</th><th>Channels</th><th>Actions</th></tr></thead>'
             f'<tbody>{rows}</tbody></table></div>' if rows else
             '<p class="hint">No backups yet. Save one before you change anything big.</p>')
    return (f'<h2>{_esc(guild.name)}</h2><p class="hint">Server ID: {guild.id}</p>{notice}'
            f'<form method="post" action="/control/backups/create" style="margin:14px 0">{hidden}'
            f'<button class="btn" type="submit">Back up this server now</button></form>{table}'
            f'<p class="hint">Keeps the latest {MAX_BACKUPS} backups. Saves roles (settings, permissions, members) and channels '
            '(permissions, topics, order). Restore only recreates roles and channels that are missing; it never edits or deletes anything. '
            'Messages, emoji, bans and bot settings are not included.</p>')


async def _authorised(server, request: web.Request):
    user = server._user(request)
    if not user or not await server._is_bot_owner(user):
        return None
    return user


def _guild(server, raw):
    raw = str(raw or "")
    if not (raw.isascii() and raw.isdigit() and len(raw) <= 20):
        return None
    return server.bot.get_guild(int(raw))


async def backup_action(server, request: web.Request) -> web.Response:
    action = request.match_info["action"]
    if action not in ("create", "delete", "restore"):
        raise web.HTTPNotFound()
    user = await _authorised(server, request)
    if user is None:
        return server._message("Access denied", "Only verified bot developers can manage backups.", 403)
    data = await request.post()
    if not server._csrf_ok(user, data.get("csrf")):
        return server._message("Session expired", "Please refresh the page and try again.", 403, user)
    guild = _guild(server, data.get("server"))
    if guild is None:
        return server._message("Unknown server", "The bot is not in that server. Nothing was changed.", 400, user)
    db, gid = server.bot.db, guild.id
    back = f"/control/database?server={gid}"
    async with server._save_locks[gid % len(server._save_locks)]:
        items = await _items(db, gid)
        if action == "create":
            items = (items + [take_backup(guild)])[-MAX_BACKUPS:]
            await _save(db, gid, items)
            log.info("Dashboard backup created by user %s for server %s", user["uid"], gid)
            return server._redirect(back + "&" + urlencode({"done": "created"}))
        target = next((b for b in items if b.get("id") == str(data.get("backup", ""))), None)
        if target is None:
            return server._message("Backup not found", "Nothing was changed.", 400, user)
        if action == "delete":
            await _save(db, gid, [b for b in items if b is not target])
            log.info("Dashboard backup deleted by user %s for server %s", user["uid"], gid)
            return server._redirect(back + "&" + urlencode({"done": "deleted"}))
        if data.get("confirm") != "yes":
            return server._message("Confirmation required", "Tick the confirmation box first. Nothing was changed.", 400, user)
        roles, channels = missing(guild, target)
        if not roles and not channels:
            return server._message("Nothing to restore", "Every role and channel in this backup already exists.", 200, user)
        reason = f"Veil dashboard restore by {user['uid']}"
        role_map, lines = await nukerestore.restore_roles(guild, roles, reason)
        lines += await nukerestore.restore_channels(guild, channels, role_map, reason)
        log.info("Dashboard restore by user %s for server %s: %d roles, %d channels attempted", user["uid"], gid, len(roles), len(channels))
        text = f"Tried to recreate {len(roles)} role(s) and {len(channels)} channel(s)."
        if lines:
            text += " Notes: " + "; ".join(nukerestore.collapse(lines))
        return server._message("Restore finished", text, 200, user)


async def backup_download(server, request: web.Request) -> web.Response:
    user = await _authorised(server, request)
    if user is None:
        return server._message("Access denied", "Only verified bot developers can download backups.", 403)
    guild = _guild(server, request.query.get("server"))
    bid = request.query.get("backup", "")
    if guild is None or not re.fullmatch(r"[0-9a-f]{8}", bid):
        raise web.HTTPNotFound()
    target = next((b for b in await _items(server.bot.db, guild.id) if b.get("id") == bid), None)
    if target is None:
        raise web.HTTPNotFound()
    log.info("Dashboard backup downloaded by user %s for server %s", user["uid"], guild.id)
    return web.Response(text=json.dumps(target, indent=2), content_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="veil-backup-{guild.id}-{bid}.json"'})
