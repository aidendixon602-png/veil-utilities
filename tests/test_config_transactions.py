"""Config snapshots, rollback and optimistic updates against actual SQL adapters."""
import asyncio
import sqlite3

import pytest

from core.db import Database


def test_config_reads_and_writes_do_not_alias_cache():
    async def go():
        db = Database(":memory:")
        await db.connect()
        try:
            source = {"nested": {"count": 1}}
            await db.set_config(1, "test", source)
            source["nested"]["count"] = 2
            snapshot = await db.get_config(1, "test")
            snapshot["nested"]["count"] = 3
            assert await db.get_config(1, "test") == {"nested": {"count": 1}}
        finally:
            await db.close()
    asyncio.run(go())


def test_failed_batch_is_rolled_back_and_not_committed_by_next_writer():
    async def go():
        db = Database(":memory:")
        await db.connect()
        try:
            await db.execute("CREATE TABLE rollback_test (id INTEGER PRIMARY KEY)")
            with pytest.raises(sqlite3.IntegrityError):
                await db.executemany("INSERT INTO rollback_test VALUES (?)", [(1,), (1,)])
            await db.execute("INSERT INTO rollback_test VALUES (?)", 2)
            assert [r[0] for r in await db.fetchall("SELECT id FROM rollback_test")] == [2]
            await db.set_config(1, "test", {"good": True})
            with pytest.raises(TypeError):
                await db.set_config(1, "test", {"invalid": object()})
            assert await db.get_config(1, "test") == {"good": True}
        finally:
            await db.close()
    asyncio.run(go())


async def concurrent_updates(first, second):
    await first.set_config(1, "counter", {"count": 0})
    def increment(doc):
        doc["count"] = doc.get("count", 0) + 1
    await asyncio.gather(*(db.update_config(1, "counter", increment, retries=100)
                           for db in [first, second] * 10))
    # Query SQL, not a possibly stale cache on a different connection.
    import json
    row = await first.fetchone("SELECT data FROM config WHERE guild_id=? AND module=?", 1, "counter")
    assert json.loads(row["data"])["count"] == 20
    await asyncio.gather(first.update_config(1, "new", lambda d: d.update(a=True)),
                         second.update_config(1, "new", lambda d: d.update(b=True)))
    row = await first.fetchone("SELECT data FROM config WHERE guild_id=? AND module=?", 1, "new")
    assert json.loads(row["data"]) == {"a": True, "b": True}


def test_concurrent_updates_across_sqlite_connections(tmp_path):
    async def go():
        first, second = [Database(str(tmp_path / "db.sqlite")) for _ in range(2)]
        await first.connect()
        await second.connect()
        try:
            await concurrent_updates(first, second)
        finally:
            await first.close()
            await second.close()
    asyncio.run(go())


def test_mutator_failure_never_publishes_or_persists():
    async def go():
        db = Database(":memory:")
        await db.connect()
        try:
            await db.set_config(1, "x", {"count": 1})
            def fail(doc):
                doc["count"] = 2
                raise ValueError("failure")
            with pytest.raises(ValueError):
                await db.update_config(1, "x", fail)
            assert await db.get_config(1, "x") == {"count": 1}
        finally:
            await db.close()
    asyncio.run(go())


@pytest.mark.parametrize('adapter', ['sqlite', 'postgres'])
def test_writer_publishes_exact_encoded_snapshot_even_if_caller_mutates_during_io(adapter):
    from unittest.mock import AsyncMock
    from core.db import PostgresDatabase
    async def go():
        db = Database(':memory:') if adapter == 'sqlite' else PostgresDatabase('unused')
        source = {'value': 1}
        async def mutate(*args):
            source['value'] = 2
        db.execute = AsyncMock(side_effect=mutate)
        await db.set_config_committed(1, 'x', source)
        assert await db.get_config(1, 'x') == {'value': 1}
    asyncio.run(go())
