"""Bot Management: developer-only extension reload with CSRF and an extension whitelist."""
from unittest.mock import AsyncMock

from core.bot import EXTENSIONS
from test_dashboard_security import BOT_OWNER, STRANGER, cookie, csrf_of, login_server, make_bot, run


def _bot():
    bot = make_bot()
    bot.extensions = {EXTENSIONS[0]: object()}
    bot.reload_extension, bot.load_extension = AsyncMock(), AsyncMock()
    return bot


def test_reload_requires_developer_csrf_and_known_extension():
    bot = _bot(); server = login_server(bot)
    async def scenario(client):
        token, headers = cookie(server, STRANGER)
        r = await client.post('/control/bot/reload', headers=headers, data={'csrf': csrf_of(server, token), 'extension': EXTENSIONS[0]})
        assert r.status == 403
        token, headers = cookie(server, BOT_OWNER)
        r = await client.post('/control/bot/reload', headers=headers, data={'extension': EXTENSIONS[0]})
        assert r.status == 403
        good = csrf_of(server, token)
        r = await client.post('/control/bot/reload', headers=headers, data={'csrf': good, 'extension': 'os'})
        assert r.status == 400
        r = await client.post('/control/bot/reload', headers=headers, data={'csrf': good, 'extension': '__all__'})
        assert r.status == 400
        assert not bot.reload_extension.called and not bot.load_extension.called
        r = await client.post('/control/bot/reload', headers=headers, allow_redirects=False,
                              data={'csrf': good, 'extension': EXTENSIONS[0]})
        assert r.status == 302
        bot.reload_extension.assert_awaited_once_with(EXTENSIONS[0])
        r = await client.post('/control/bot/reload', headers=headers, allow_redirects=False,
                              data={'csrf': good, 'extension': EXTENSIONS[1]})
        bot.load_extension.assert_awaited_once_with(EXTENSIONS[1])
        page = await (await client.get('/control/bot', headers=headers)).text()
        assert 'Reload all extensions' in page and EXTENSIONS[0] in page
    run(server, scenario)
