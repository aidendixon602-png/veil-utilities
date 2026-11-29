"""Dashboard server backups: developer-only, CSRF-protected, additive restore, JSON download."""
import json
from types import SimpleNamespace as NS

import discord

from core.dashboard_backups import MAX_BACKUPS, missing
from test_dashboard_security import BOT_OWNER, GUILD_ID, STRANGER, cookie, csrf_of, login_server, make_bot, run


def _bot():
    bot = make_bot()
    guild = bot.guilds[0]
    role = NS(id=77, name="Mods", managed=False, is_default=lambda: False, guild=guild, permissions=NS(value=8),
              colour=NS(value=5), hoist=True, mentionable=False, position=3, members=[NS(id=1)])
    guild.roles = [NS(id=1, name="@everyone", managed=False, is_default=lambda: True), role]
    guild.channels = [NS(id=5, name="general", type=discord.ChannelType.text)]
    return bot


def test_backup_create_download_delete_and_access_rules():
    bot = _bot(); server = login_server(bot)
    async def scenario(client):
        token, headers = cookie(server, STRANGER)
        r = await client.post('/control/backups/create', headers=headers, data={'csrf': csrf_of(server, token), 'server': GUILD_ID})
        assert r.status == 403
        token, headers = cookie(server, BOT_OWNER)
        good = csrf_of(server, token)
        r = await client.post('/control/backups/create', headers=headers, data={'server': GUILD_ID})
        assert r.status == 403 and not bot.db.writes
        r = await client.post('/control/backups/create', headers=headers, allow_redirects=False, data={'csrf': good, 'server': GUILD_ID})
        assert r.status == 302
        saved = bot.db.store[(GUILD_ID, 'backups')]['items']
        assert len(saved) == 1 and [x['name'] for x in saved[0]['roles']] == ['Mods'] and saved[0]['channels'][0]['name'] == 'general'
        bid = saved[0]['id']
        page = await (await client.get(f'/control/database?server={GUILD_ID}', headers=headers)).text()
        assert 'Back up this server now' in page and bid in page
        r = await client.get(f'/control/backups/download?server={GUILD_ID}&backup={bid}', headers=headers)
        assert r.status == 200 and json.loads(await r.text())['id'] == bid
        assert (await client.get(f'/control/backups/download?server={GUILD_ID}&backup=../x', headers=headers)).status == 404
        r = await client.post('/control/backups/restore', headers=headers, data={'csrf': good, 'server': GUILD_ID, 'backup': bid})
        assert r.status == 400
        r = await client.post('/control/backups/delete', headers=headers, allow_redirects=False, data={'csrf': good, 'server': GUILD_ID, 'backup': bid})
        assert r.status == 302 and bot.db.store[(GUILD_ID, 'backups')]['items'] == []
        for _ in range(MAX_BACKUPS + 2):
            await client.post('/control/backups/create', headers=headers, allow_redirects=False, data={'csrf': good, 'server': GUILD_ID})
        assert len(bot.db.store[(GUILD_ID, 'backups')]['items']) == MAX_BACKUPS
    run(server, scenario)


def test_missing_only_lists_what_no_longer_exists():
    guild = _bot().guilds[0]
    from core.dashboard_backups import take_backup
    backup = take_backup(guild)
    assert missing(guild, backup) == ([], [])
    guild.roles = guild.roles[:1]
    guild.channels = []
    roles, channels = missing(guild, backup)
    assert [r['name'] for r in roles] == ['Mods'] and [c['name'] for c in channels] == ['general']
