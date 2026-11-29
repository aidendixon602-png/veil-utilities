"""Saved levels from the short-lived rename (Co-Owner, Manager) and the old Mod key move to the current names when
the bot starts, and the level list shows every level in order."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cogs.permissions import Permissions
from core import perms
from core.db import Database


def test_saved_levels_are_migrated_when_the_cog_loads():
    async def go():
        db = Database(":memory:")
        await db.connect()
        try:
            await db.set_config(10, "permlevels", {"users": {"1": "supremeleader", "2": "overseer", "3": "botmanager"},
                                                   "roles": {"3": "mod"}, "overrides": {}})
            await db.set_config(11, "permlevels", {"users": {"4": "admin"}})
            db._cache.clear()  # as after a restart: nothing cached yet
            cog = Permissions(SimpleNamespace(db=db))
            await cog.cog_load()
            db._cache.clear()
            assert (await db.get_config(10, "permlevels"))["users"] == {"1": "coowner", "2": "manager", "3": "headadmin"}
            assert (await db.get_config(10, "permlevels"))["roles"] == {"3": "moderator"}
            assert (await db.get_config(11, "permlevels"))["users"] == {"4": "admin"}
        finally:
            await db.close()
    asyncio.run(go())


def test_the_level_list_is_numbered_highest_first():
    async def go():
        db = SimpleNamespace(get_config=AsyncMock(return_value={"users": {"5": "manager", "6": "manager"},
                                                                "roles": {"7": "moderator"}}),
                             set_config=AsyncMock())
        cog = Permissions(SimpleNamespace(db=db))
        ctx = SimpleNamespace(guild=SimpleNamespace(id=10), clean_prefix=",",
                              author=SimpleNamespace(display_name="weba_waz",
                                                     display_avatar=SimpleNamespace(url="https://cdn.example/a.png")),
                              paginate=AsyncMock())
        await Permissions.permlevels.callback(cog, ctx)
        pages = ctx.paginate.await_args.args[0]
        assert len(pages) == 1
        text = "\n".join(page.description for page in pages)
        order = [line.split("**")[1] for line in text.splitlines() if line.startswith("`") and "**" in line]
        assert order == ["Developer", "Server Owner", "Co-Owner", "Manager", "Head Admin",
                         "Admin", "Moderator", "Helper"]
        assert "all bot permissions except `administrator` · 2 members" in text
        assert "`manage_guild`, `manage_webhooks`, `manage_expressions`, `mention_everyone` + Admin" in text
        assert "`moderate_members`" in text
        assert "`warn`, `timeout` (1h), `cases`" in text
        assert "veil_warn" not in text and "bot_manager" not in text
        assert "· 1 role" in text and "rank 7" not in text  # internal numbers stay internal
        assert pages[0].author.name == "weba_waz"
        assert "Page 1/1 (8 entries) · ,perm add <member|role> <level>" == pages[0].footer.text
    asyncio.run(go())


def test_role_permission_view_only_lists_roles_in_rank_order():
    async def go():
        db = SimpleNamespace(get_config=AsyncMock(return_value={"users": {"3": "admin"},
                                                                "roles": {"7": "moderator", "8": "admin"}}),
                             set_config=AsyncMock())
        cog = Permissions(SimpleNamespace(db=db))
        ctx = SimpleNamespace(guild=SimpleNamespace(id=10), paginate=AsyncMock())
        await Permissions.up_roles.callback(cog, ctx)
        text = ctx.paginate.await_args.args[0][0].description
        assert text.index("<@&8>") < text.index("<@&7>")
        assert "<@3>" not in text
    asyncio.run(go())


def test_failed_permission_write_does_not_change_cached_or_persisted_grants():
    async def go():
        db = Database(":memory:")
        await db.connect()
        try:
            original = {"users": {"42": "helper"}, "roles": {}}
            await db.set_config_committed(10, "permlevels", original)
            cog = Permissions(SimpleNamespace(db=db))
            updated = await cog.cfg(10)
            updated["users"]["42"] = "admin"
            execute = db.execute
            db.execute = AsyncMock(side_effect=RuntimeError("storage failed"))
            try:
                import pytest
                with pytest.raises(RuntimeError, match="storage failed"):
                    await cog.save(10, updated)
                assert (await db.get_config(10, "permlevels"))["users"]["42"] == "helper"
            finally:
                db.execute = execute
            db._cache.clear()
            assert (await db.get_config(10, "permlevels"))["users"]["42"] == "helper"
            await cog.save(10, updated)
            assert (await db.get_config(10, "permlevels"))["users"]["42"] == "admin"
        finally:
            await db.close()
    asyncio.run(go())


def test_failed_migration_does_not_publish_uncommitted_cached_values():
    async def go():
        db = Database(":memory:")
        await db.connect()
        try:
            await db.set_config_committed(10, "permlevels", {"users": {"42": "mod"}})
            cog = Permissions(SimpleNamespace(db=db))
            db.execute = AsyncMock(side_effect=RuntimeError("storage failed"))
            import pytest
            with pytest.raises(RuntimeError, match="storage failed"):
                await cog.cfg(10)
            assert (await db.get_config(10, "permlevels"))["users"]["42"] == "mod"
        finally:
            await db.close()
    asyncio.run(go())


def test_new_bot_manager_is_distinct_and_old_saved_key_is_not_promoted():
    cfg = {'users': {'1': 'botmanager', '2': 'headadmin', '4': 'bot_manager'}, 'roles': {'3': 'botmanager'}}
    assert perms.migrate(cfg)
    assert cfg['users'] == {'1': 'headadmin', '2': 'headadmin', '4': 'manager'}
    assert cfg['roles'] == {'3': 'headadmin'}
    assert perms.resolve_key(cfg, 'Bot Manager') == 'manager'
    cfg['users']['4'] = perms.resolve_key(cfg, 'botmanager')
    assert not perms.migrate(cfg)
    assert cfg['users']['4'] == 'manager'
    assert perms.PRESETS['headadmin'][1] < perms.PRESETS['manager'][1] < perms.PRESETS['coowner'][1]
