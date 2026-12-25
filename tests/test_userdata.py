"""The ,privacy commands: what the bot holds about a user, erasing the personal parts, keeping the safety records."""
from __future__ import annotations

import asyncio
from collections import defaultdict, deque
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

from cogs.utility import PrivacyDeleteView, Utility
from core import userdata
from core.db import Database

USER = 111
OTHER = 222
GUILD = 5
_DBS: list[Database] = []


async def make_db():
    db = Database(":memory:")
    await db.connect()
    _DBS.append(db)
    return db


def run(coro):
    async def _runner():
        try:
            return await coro
        finally:
            while _DBS:
                await _DBS.pop().close()
    return asyncio.run(_runner())


async def seed(db):
    """Personal rows for USER and OTHER, plus safety rows that mention USER."""
    for uid in (USER, OTHER):
        await db.execute("INSERT INTO selfprefix (user_id, prefix) VALUES (?, ?)", uid, "!")
        await db.execute("INSERT INTO levels (guild_id, user_id, xp, level) VALUES (?, ?, 10, 1)", GUILD, uid)
        await db.execute("INSERT INTO reminders (user_id, channel_id, due, content, created) VALUES (?, 1, 2, 'x', 3)", uid)
        await db.execute("INSERT INTO afk (guild_id, user_id, reason, since) VALUES (?, ?, 'away', 1)", GUILD, uid)
        await db.execute("INSERT INTO warns (guild_id, user_id, mod_id, reason, created_at) VALUES (?, ?, 9, 'r', 1)",
                         GUILD, uid)
        await db.execute("INSERT INTO cases (guild_id, case_num, user_id, mod_id, action, reason, created_at) "
                         "VALUES (?, ?, ?, 9, 'ban', 'r', 1)", GUILD, uid * 10, uid)
    # safety records about USER
    await db.execute("INSERT INTO globalbans (user_id, mod_id, reason, at) VALUES (?, 9, 'spam', 1)", USER)
    await db.execute("INSERT INTO blacklist (id, reason) VALUES (?, 'bad')", USER)
    await db.execute("INSERT INTO security_incidents (incident_id, kind, severity, guild_id, actor_id, summary, action, "
                     "details, deliveries, created_at, next_attempt, state) VALUES ('i1', 'k', 'high', '5', ?, 's', 'a', "
                     "'d', '[]', 1, NULL, 'done')", str(USER))
    await db.execute("INSERT INTO staff_audit (guild_id, branch, user_id, actor_id, action, details, created_at) "
                     "VALUES (?, 'police', ?, 9, 'appoint', '{}', 1)", GUILD, USER)


def test_erase_removes_personal_rows_for_the_user_only_and_keeps_safety_records():
    async def go():
        db = await make_db()
        await seed(db)
        before_kept = await userdata.kept_counts(db, USER)
        assert sum((await userdata.counts(db, USER)).values()) > 0
        removed = await userdata.erase(db, USER)
        assert removed["custom prefix"] == 1 and removed["warnings"] == 1 and removed["moderation cases"] == 1
        after = await userdata.counts(db, USER)
        assert sum(after.values()) == 0
        # the other user is untouched
        assert (await userdata.counts(db, OTHER))["custom prefix"] == 1
        assert (await userdata.counts(db, OTHER))["warnings"] == 1
        # safety records stay exactly as they were
        assert await userdata.kept_counts(db, USER) == before_kept
        assert before_kept["bans and global bans"] == 1 and before_kept["blacklist entry"] == 1
        assert before_kept["security incidents"] == 1 and before_kept["staff audit entries"] == 1
    run(go())


def test_forget_memory_drops_only_this_users_cached_messages():
    async def go():
        ai = SimpleNamespace(history=defaultdict(lambda: deque(maxlen=12)))
        ai.history[(1, USER)].extend([{"role": "user"}, {"role": "assistant"}])
        ai.history[(1, OTHER)].append({"role": "user"})
        snipe = SimpleNamespace(
            deleted={1: deque([{"author": SimpleNamespace(id=USER)}, {"author": SimpleNamespace(id=OTHER)}], maxlen=50)},
            edited={1: deque([{"author": SimpleNamespace(id=USER)}], maxlen=50)},
            reactions={1: deque([{"user": USER}, {"user": OTHER}], maxlen=50)})
        dropped = userdata.forget_memory([ai, snipe], USER)
        assert dropped == 2 + 1 + 1 + 1  # ai history pair, deleted, edited, reaction
        assert (1, USER) not in ai.history and (1, OTHER) in ai.history
        assert [e["author"].id for e in snipe.deleted[1]] == [OTHER]
        assert len(snipe.edited[1]) == 0
        assert [e["user"] for e in snipe.reactions[1]] == [OTHER]
        assert snipe.deleted[1].maxlen == 50
    run(go())


def _interaction(user_id):
    return SimpleNamespace(user=SimpleNamespace(id=user_id),
                           response=SimpleNamespace(edit_message=AsyncMock(), send_message=AsyncMock()),
                           edit_original_response=AsyncMock())


def test_only_the_person_who_asked_can_confirm_and_confirming_erases_their_data():
    async def go():
        db = await make_db()
        await seed(db)
        cog = SimpleNamespace(bot=SimpleNamespace(db=db, cogs={}))
        view = PrivacyDeleteView(USER, cog)

        stranger = _interaction(OTHER)
        assert await view.interaction_check(stranger) is False
        stranger.response.send_message.assert_awaited_once()
        assert (await userdata.counts(db, USER))["custom prefix"] == 1  # nothing deleted by the stranger

        owner = _interaction(USER)
        assert await view.interaction_check(owner) is True
        await view.confirm.callback(owner)
        assert sum((await userdata.counts(db, USER)).values()) == 0
        assert (await userdata.kept_counts(db, USER))["bans and global bans"] == 1
        # the result is shown and the buttons are removed
        kwargs = owner.edit_original_response.await_args.kwargs
        assert kwargs["view"] is None and isinstance(kwargs["embed"], discord.Embed)
        assert "Kept on purpose" in kwargs["embed"].description
    run(go())


def test_cancel_deletes_nothing():
    async def go():
        db = await make_db()
        await seed(db)
        cog = SimpleNamespace(bot=SimpleNamespace(db=db, cogs={}))
        view = PrivacyDeleteView(USER, cog)
        it = _interaction(USER)
        await view.cancel.callback(it)
        assert (await userdata.counts(db, USER))["custom prefix"] == 1
        assert "Nothing was deleted" in it.response.edit_message.await_args.kwargs["content"]
    run(go())


def test_status_lists_held_data_and_what_is_kept():
    async def go():
        db = await make_db()
        await seed(db)
        cog = Utility(SimpleNamespace(db=db, cogs={}, user=None))
        ctx = SimpleNamespace(author=SimpleNamespace(id=USER), clean_prefix=",", send=AsyncMock())
        await cog.privacy_status.callback(cog, ctx)
        text = ctx.send.await_args.kwargs["embed"].description
        assert "custom prefix: 1" in text and "warnings: 1" in text
        assert "Kept on purpose" in text and "bans and global bans: 1" in text
        assert ",privacy delete" in text
    run(go())


def test_policy_link_points_at_the_policy_document():
    assert userdata.PRIVACY_URL.endswith("/docs/PRIVACY.md")
