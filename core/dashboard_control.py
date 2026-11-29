"""Developer control center views backed by existing bot state and database records."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from urllib.parse import urlencode

from aiohttp import web

from core.dashboard import _esc

log = logging.getLogger('veil.dashboard')

SECTIONS = {
    'overview': ('Overview', '/', 'overview'),
    'servers': ('All servers', '/servers', 'general'),
    'security': ('Security Center', '/control/security', 'rules'),
    'moderation': ('Moderation Center', '/control/moderation', 'trusted'),
    'roblox': ('Roblox Security', '/control/roblox', 'roblox'),
    'diagnostics': ('Logs & Diagnostics', '/control/diagnostics', 'logging'),
    'bot': ('Bot Management', '/control/bot', 'automod'),
    'database': ('Database & Backups', '/control/database', 'logging'),
    'settings': ('Developer Settings', '/control/settings', 'access'),
}


def navigation(active: str) -> str:
    """Global sidebar links.

    "Servers" is the canonical inventory and is always present (it used to be listed
    in SECTIONS and 404ed, which left the sidebar with no way back to the list). The
    server workspace below it highlights the matching section for server pages, so the
    two navigation blocks never disagree about where you are.
    """
    from core.dashboard import _dashboard_icon
    out = '<span class="nav-label">DEVELOPER</span>'
    items = [('servers', ('All servers', '/servers', 'general')), *(
        (key, value) for key, value in SECTIONS.items() if key != 'servers')]
    for key, (title, href, icon) in items:
        selected = ' active" aria-current="page' if key == active else ''
        out += (f'<a class="nav-link{selected}" href="{href}" title="{_esc(title)}" aria-label="{_esc(title)}"><span class="nav-icon" aria-hidden="true">'
                f'{_dashboard_icon(icon)}</span><span class="nav-text">{title}</span></a>')
    return out


def heading(title, description):
    return (f'<div class="page-heading"><div><p class="eyebrow">VEIL / DEVELOPER CONTROL CENTER</p>'
            f'<h1>{_esc(title)}</h1><p>{_esc(description)}</p></div></div>')


def card(title, value, detail):
    return (f'<div class="stat-card"><div class="stat-lbl">{_esc(title)}</div><div class="stat-val">{_esc(value)}</div>'
            f'<div class="stat-foot">{_esc(detail)}</div></div>')


def timestamp(value):
    try:
        return datetime.fromtimestamp(float(value), timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
    except (TypeError, ValueError, OverflowError, OSError):
        return 'Unavailable'


def selector(guilds, selected, section):
    options = '<option value="">Choose a server</option>'
    for guild in sorted(guilds, key=lambda g: (g.name.casefold(), g.id)):
        options += (f'<option value="{guild.id}"{" selected" if guild.id == selected else ""}>'
                    f'{_esc(guild.name)} · {guild.id}</option>')
    return (f'<form class="control-picker" method="get" action="/control/{section}">'
            f'<div class="form-group"><label for="server">Discord server</label><select id="server" name="server">{options}</select></div>'
            '<button class="btn" type="submit">Open server</button></form>')


def select_guild(server, request):
    raw = request.query.get('server', '')
    if not raw:
        return None, None
    if not raw.isascii() or not raw.isdigit() or len(raw) > 20:
        return None, 'Invalid server selection.'
    guild = server.bot.get_guild(int(raw))
    return (guild, None) if guild else (None, 'The bot is not in that server.')


async def overview(server, user):
    import time
    guilds = list(server.bot.guilds)
    check = getattr(server.bot, 'is_authorized', None)
    auth = str(sum(bool(check(g.id)) for g in guilds)) if callable(check) else 'Unavailable'
    ready = getattr(server.bot, 'is_ready', None)
    state = ('Ready' if ready() else 'Not ready') if callable(ready) else 'Unavailable'
    started = getattr(server.bot, 'started_at', None)
    if isinstance(started, (int, float)) and not isinstance(started, bool) and 0 < started <= time.time():
        minutes = int((time.time() - started) / 60)
        uptime = f'{minutes // 60}h {minutes % 60}m'
    else:
        uptime = 'Unavailable'
    try:
        row = await server.bot.db.fetchone("SELECT COUNT(*) AS count FROM security_incidents WHERE state IN ('open','containing')")
        incidents = str(row['count'])
    except Exception:
        incidents = 'Unavailable'
    return (heading('Developer overview', 'An operational starting point for your Veil deployment.') +
            '<div class="stats">' + card('Gateway status', state, 'Local bot readiness, not an external health check') +
            card('Bot uptime', uptime, 'Since this bot process started') + card('Joined servers', str(len(guilds)), 'Gateway cache') +
            card('Authorized servers', auth, 'Joined servers currently authorized') +
            card('Open incident records', incidents, 'Stored open/containing records; not a live alert count') + '</div>' +
            '<div class="control-grid"><section class="card"><div class="card-head"><div><h2>Workspace</h2>'
            '<p>Manage your servers using the existing Veil configuration.</p></div></div>'
            '<div class="control-links"><a href="/servers">Server inventory <span>↗</span></a>'
            '<a href="/authorization">Server authorization <span>↗</span></a>'
            '<a href="/control/security">Security center <span>↗</span></a>'
            '<a href="/control/roblox">Roblox groups <span>↗</span></a></div></section>'
            '<section class="card"><div class="card-head"><div><h2>Operational context</h2>'
            '<p>Read before taking action</p></div></div><p class="hint">Protection is best effort. Discord permissions, '
            'hierarchy, audit delivery and API availability affect detection and recovery. '
            'Roblox monitoring and automatic recovery are not implemented. Server backups are on the Database &amp; Backups page.</p>'
            '<p class="hint">Live API health and recent developer activity are not available here.</p></section></div>')


async def page(server, request: web.Request, section: str | None = None) -> web.Response:
    user = server._user(request)
    if not user:
        return server._redirect('/login')
    if not await server._is_bot_owner(user):
        return server._message('Access denied', 'Only verified bot developers can use this dashboard.', 403)
    section = section or request.match_info.get('section')
    if section not in SECTIONS or section == 'servers':
        raise web.HTTPNotFound()
    title = SECTIONS[section][0]
    if section == 'overview':
        body = await overview(server, user)
    elif section in ('security', 'moderation', 'roblox', 'diagnostics'):
        guild, error = select_guild(server, request)
        body = heading(title, 'Select a joined server to inspect the information available in Veil.')
        body += '<section class="card">' + selector(server.bot.guilds, guild.id if guild else None, section)
        if error:
            body += f'<div class="note bad">{_esc(error)}</div>'
        elif not guild:
            # An empty page with one dropdown looks broken; point at every server instead.
            links = ''.join(
                f'<a href="/control/{section}?server={g.id}">{_esc(g.name)} <span aria-hidden="true">→</span></a>'
                for g in sorted(server.bot.guilds, key=lambda g: g.name.casefold()))
            body += ('<p class="hint">Choose a server above, or open one directly:</p>'
                     f'<div class="control-links">{links}</div>'
                     if links else
                     '<p class="hint">Veil has not joined a server yet, so there is nothing to inspect.</p>')
        else:
            gid = guild.id
            body += f'<h2>{_esc(guild.name)}</h2><p class="hint">Server ID: {gid}</p>'
            if section == 'security':
                body += (f'<div class="control-links"><a href="/servers/{gid}/features?section=rules">Antinuke and trust settings ↗</a>'
                         f'<a href="/servers/{gid}">Logging and security settings ↗</a></div>'
                         '<p class="hint">Anti-raid management and incident recovery are not available in this dashboard. '
                         'Use existing Discord commands where supported. Settings do not guarantee protection.</p>')
                body += await incidents(server, gid)
            elif section == 'roblox':
                body += (f'<div class="control-links"><a href="/servers/{gid}/roblox">Open Roblox group connection ↗</a></div>'
                         '<p class="hint">Public metadata and individually confirmed member role changes. Group monitoring, raid detection, lockdown, '
                         'backups and recovery are not implemented. Open Cloud credentials stay on the host.</p>')
            elif section == 'diagnostics':
                body += (f'<div class="control-links"><a href="/servers/{gid}">Configure log routing ↗</a></div>'
                         '<p class="hint">Discord log channels remain the source for event logs. A searchable log archive '
                         'and API error history are not available in this dashboard.</p>')
            else:
                body += await cases(server, request, gid)
        body += '</section>'
    elif section == 'bot':
        body = bot_body(server, user, request)
    elif section == 'database':
        from core.db import Database, PostgresDatabase
        db = server.bot.db
        kind = 'SQLite' if isinstance(db, Database) else 'PostgreSQL' if isinstance(db, PostgresDatabase) else 'Unknown'
        try:
            await db.fetchone('SELECT 1 AS ok')
            status = 'Query succeeded'
        except Exception:
            status = 'Query unavailable'
        body = (heading(title, 'Database status and per-server backups. Developer access only.') +
                f'<section class="card"><h2>Database</h2><p class="hint">Backend: {_esc(kind)} · {_esc(status)}. '
                'This query is not a full integrity check. Back up the database file or server itself with your host\'s own procedure.</p></section>')
        guild, error = select_guild(server, request)
        body += ('<section class="card"><div class="card-head"><div><h2>Server backups</h2>'
                 '<p>Save a server\'s roles and channels, download them, or recreate what is missing.</p></div></div>' +
                 selector(server.bot.guilds, guild.id if guild else None, 'database'))
        if error:
            body += f'<div class="note bad">{_esc(error)}</div>'
        elif guild:
            from core.dashboard_backups import backups_ui
            body += await backups_ui(server, user, guild, request.query.get('done'))
        else:
            body += '<p class="hint">Choose a server to see and manage its backups.</p>'
        body += '</section>'
    else:
        body = (heading(title, 'Your developer session and access boundaries.') +
                f'<section class="card"><h2>Current session</h2><p class="hint">Discord user ID: {_esc(user["uid"])} · '
                'Expires within 12 hours. Logging out revokes this session in this process.</p>'
                '<p class="hint">Developer identities come from bot configuration and Discord application ownership or team membership. '
                'They cannot be changed here. Session inventory and remote session revocation are not available.</p></section>')
    if not await server._is_bot_owner(user):
        return server._message('Access denied', 'Developer access changed.', 403)
    return server._page(title, body, user, active=section, developer=True)


async def cases(server, request, guild_id):
    raw_page = request.query.get('page', '1')
    page_num = min(int(raw_page), 10000) if raw_page.isascii() and raw_page.isdigit() and len(raw_page) <= 5 else 1
    page_num = max(page_num, 1)
    try:
        rows = await server.bot.db.fetchall(
            'SELECT case_num, user_id, mod_id, action, created_at FROM cases WHERE guild_id=? '
            'ORDER BY case_num DESC LIMIT ? OFFSET ?', guild_id, 26, (page_num - 1) * 25)
    except Exception:
        return '<div class="note bad">Case history is unavailable. No action was taken.</div>'
    html = ('<h2>Moderation cases</h2><p class="hint">Stored case records only; not all Discord moderation actions create a case. '
            'Reasons are omitted from this view.</p><div class="table-wrap"><table><thead><tr>'
            '<th>Case</th><th>Action</th><th>Target ID</th><th>Moderator ID</th><th>Created</th></tr></thead><tbody>')
    for row in rows[:25]:
        html += (f'<tr><td>{_esc(row["case_num"])}</td><td>{_esc(row["action"])}</td><td>{_esc(row["user_id"])}</td>'
                 f'<td>{_esc(row["mod_id"])}</td><td>{_esc(timestamp(row["created_at"]))}</td></tr>')
    if not rows:
        html += '<tr><td colspan="5">No stored cases on this page.</td></tr>'
    html += '</tbody></table></div><div class="control-pagination">'
    if page_num > 1:
        html += f'<a class="btn btn-plain" href="?server={guild_id}&amp;page={page_num - 1}">Previous</a>'
    if len(rows) > 25 and page_num < 10000:
        html += f'<a class="btn btn-plain" href="?server={guild_id}&amp;page={page_num + 1}">Next</a>'
    return html + '</div><p class="hint">Moderation actions and bulk operations are not exposed here.</p>'


async def incidents(server, guild_id):
    try:
        rows = await server.bot.db.fetchall(
            'SELECT incident_id, kind, severity, state, created_at FROM security_incidents WHERE guild_id=? '
            'ORDER BY created_at DESC LIMIT 25', str(guild_id))
    except Exception:
        return '<div class="note bad">Security incident history is unavailable.</div>'
    html = ('<h2>Recent incident records</h2><p class="hint">Latest 25 records for this server; '
            'incident state does not prove whether a threat is ongoing. Details and delivery state are not shown.</p>'
            '<div class="table-wrap"><table><thead><tr><th>Incident ID</th><th>Kind</th><th>Severity</th>'
            '<th>Stored state</th><th>Created</th></tr></thead><tbody>')
    for row in rows:
        html += (f'<tr><td>{_esc(row["incident_id"])}</td><td>{_esc(row["kind"])}</td>'
                 f'<td>{_esc(row["severity"])}</td><td>{_esc(row["state"])}</td>'
                 f'<td>{_esc(timestamp(row["created_at"]))}</td></tr>')
    if not rows:
        html += '<tr><td colspan="5">No stored incidents.</td></tr>'
    return html + '</tbody></table></div>'


# ------------------------------------------------------------------ bot management
def _extension_names() -> list[str]:
    from core.bot import EXTENSIONS
    return list(EXTENSIONS)


def bot_body(server, user, request) -> str:
    bot, names = server.bot, _extension_names()
    loaded = set(getattr(bot, 'extensions', None) or {})
    latency = getattr(bot, 'latency', None)
    ping = f'{round(latency * 1000)} ms' if isinstance(latency, (int, float)) and latency == latency else 'Unavailable'
    started = getattr(bot, 'started_at', None)
    secs = max(0, int(time.time() - started)) if isinstance(started, (int, float)) else None
    up = 'Unavailable' if secs is None else f'{secs // 3600}h {secs % 3600 // 60}m'
    stats = ('<div class="stats">' + card('Gateway latency', ping, 'Discord heartbeat') +
             card('Uptime', up, 'Since this process started') +
             card('Servers', str(len(getattr(bot, 'guilds', ()) or ())), 'Joined by Veil') +
             card('Extensions', f'{len(loaded & set(names))}/{len(names)}', 'Loaded in this process') + '</div>')
    q = request.query
    notice = ''
    if q.get('ok', '').isdigit():
        failed = [n for n in q.get('fail', '').split(',') if n in names]
        notice = (f'<div class="note bad">Reloaded {int(q["ok"])}. Failed: {_esc(", ".join(failed))}. See the bot console.</div>'
                  if failed else f'<div class="note ok">Done. {int(q["ok"])} extension(s) updated.</div>')
    token = f'<input type="hidden" name="csrf" value="{_esc(user["csrf"])}">'
    rows = ''
    for name in names:
        on = name in loaded
        rows += (f'<tr><td>{_esc(name)}</td><td><span class="tag{" on" if on else ""}">{"Loaded" if on else "Not loaded"}</span></td>'
                 f'<td><form class="inline" method="post" action="/control/bot/reload">{token}'
                 f'<input type="hidden" name="extension" value="{_esc(name)}">'
                 f'<button class="btn btn-plain" type="submit">{"Reload" if on else "Load"}</button></form></td></tr>')
    return (heading('Bot Management', 'Live bot status and extension controls. Developer access only.') + notice + stats +
            '<section class="card"><div class="card-head"><div><h2>Extensions</h2>'
            '<p>Reload one extension after editing its code, or load one that failed at startup.</p></div></div>'
            f'<div class="table-wrap"><table><thead><tr><th>Extension</th><th>Status</th><th>Action</th></tr></thead><tbody>{rows}</tbody></table></div>'
            f'<form method="post" action="/control/bot/reload" style="margin-top:16px">{token}'
            '<input type="hidden" name="extension" value="__all__">'
            '<label class="confirm-choice"><input type="checkbox" name="confirm" value="yes"> I understand this reloads every extension and may briefly interrupt commands and music.</label>'
            '<button class="btn" type="submit">Reload all extensions</button></form>'
            '<p class="hint">Restart, shutdown and shell access are not exposed here.</p></section>')


async def bot_reload(server, request: web.Request) -> web.Response:
    user = server._user(request)
    if not user or not await server._is_bot_owner(user):
        return server._message('Access denied', 'Only verified bot developers can control the bot.', 403)
    data = await request.post()
    if not server._csrf_ok(user, data.get('csrf')):
        return server._message('Session expired', 'Please refresh the page and try again.', 403, user)
    names, target = _extension_names(), str(data.get('extension', ''))
    if target == '__all__':
        if data.get('confirm') != 'yes':
            return server._message('Confirmation required', 'Tick the confirmation box first. Nothing was changed.', 400, user)
        todo = names
    elif target in names:
        todo = [target]
    else:
        return server._message('Unknown extension', 'No change was made.', 400, user)
    bot, ok, failed = server.bot, 0, []
    lock = server.__dict__.setdefault('_reload_lock', asyncio.Lock())
    async with lock:
        for name in todo:
            try:
                if name in (getattr(bot, 'extensions', None) or {}):
                    await bot.reload_extension(name)
                else:
                    await bot.load_extension(name)
                ok += 1
            except Exception as exc:
                log.warning('Dashboard extension update failed (%s): %s', name, type(exc).__name__)
                failed.append(name)
    log.info('Dashboard extension update by user %s: %d ok, %d failed', user['uid'], ok, len(failed))
    return server._redirect('/control/bot?' + urlencode({'ok': ok, 'fail': ','.join(failed)}))
