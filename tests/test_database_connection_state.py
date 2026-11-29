"""Database lifecycle facts used by the startup console; no production services."""
import asyncio
import sqlite3
from unittest.mock import AsyncMock, MagicMock

import asyncpg
import pytest

from core import db as db_module
from core.db import Database, PostgresDatabase


def test_sqlite_connection_state_before_connect_after_close_and_reconnect():
    async def go():
        db = Database(":memory:")
        assert db.is_connected is False
        await db.close()
        for _ in range(2):
            try:
                await db.connect()
                assert db.is_connected is True
                assert (await db.fetchone("SELECT 1"))[0] == 1
            finally:
                await db.close()
            assert db.is_connected is False
            assert db.conn is None
        await db.close()
        assert db.is_connected is False

    asyncio.run(go())


def test_sqlite_failed_open_remains_disconnected(monkeypatch):
    async def go():
        db = Database(":memory:")
        monkeypatch.setattr(db_module.aiosqlite, "connect",
                            AsyncMock(side_effect=sqlite3.OperationalError("open interrupted")))
        with pytest.raises(sqlite3.OperationalError, match="open interrupted"):
            await db.connect()
        assert db.is_connected is False
        assert db.conn is None
        await db.close()

    asyncio.run(go())


@pytest.mark.parametrize("phase", ["execute", "executescript", "commit"])
@pytest.mark.parametrize("error_type", [RuntimeError, asyncio.CancelledError])
def test_sqlite_failed_or_cancelled_setup_closes_unpublished_connection(monkeypatch, phase, error_type):
    async def go():
        db = Database(":memory:")
        original_connect = db_module.aiosqlite.connect
        opened = []

        async def fail(*args, **kwargs):
            assert db.is_connected is False
            raise error_type("setup interrupted")

        async def connect(path):
            conn = await original_connect(path)
            opened.append(conn)
            setattr(conn, phase, AsyncMock(side_effect=fail))
            return conn

        monkeypatch.setattr(db_module.aiosqlite, "connect", connect)
        try:
            with pytest.raises(error_type, match="setup interrupted"):
                await db.connect()
            assert db.is_connected is False
            assert db.conn is None
            assert len(opened) == 1
            # A real aiosqlite handle must have been closed, not just hidden from the summary.
            with pytest.raises(ValueError, match="no active connection"):
                await opened[0].cursor()
        finally:
            await db.close()
            for conn in opened:
                await conn.close()

    asyncio.run(go())


@pytest.mark.parametrize("error_type", [OSError, asyncpg.PostgresError, asyncio.CancelledError])
def test_postgres_failed_or_cancelled_open_remains_disconnected(monkeypatch, error_type):
    async def go():
        db = PostgresDatabase("postgresql://unused")
        assert db.is_connected is False
        monkeypatch.setattr(asyncpg, "create_pool", AsyncMock(side_effect=error_type("open interrupted")))
        expected = asyncio.CancelledError if error_type is asyncio.CancelledError else RuntimeError
        with pytest.raises(expected, match="open interrupted"):
            await db.connect()
        assert db.is_connected is False
        assert db.pool is None
        await db.close()

    asyncio.run(go())


@pytest.mark.parametrize("phase", ["acquire", "schema", "transaction", "migration"])
@pytest.mark.parametrize("error_type", [RuntimeError, asyncio.CancelledError])
def test_postgres_failed_or_cancelled_setup_closes_unpublished_pool(monkeypatch, phase, error_type):
    async def go():
        db = PostgresDatabase("postgresql://unused")
        conn = MagicMock()
        conn.execute = AsyncMock()
        conn.fetch = AsyncMock(return_value=[])
        pool = MagicMock()
        pool.close = AsyncMock()
        pool.acquire.return_value.__aenter__.return_value = conn
        monkeypatch.setattr(asyncpg, "create_pool", AsyncMock(return_value=pool))

        async def fail(*args, **kwargs):
            assert db.is_connected is False
            raise error_type("setup interrupted")

        operation = {
            "acquire": pool.acquire.return_value.__aenter__,
            "schema": conn.execute,
            "transaction": conn.transaction.return_value.__aenter__,
            "migration": conn.fetch,
        }[phase]
        operation.side_effect = fail
        with pytest.raises(error_type, match="setup interrupted"):
            await db.connect()
        assert db.is_connected is False
        assert db.pool is None
        pool.close.assert_awaited_once()
        await db.close()
        pool.close.assert_awaited_once()

    asyncio.run(go())
