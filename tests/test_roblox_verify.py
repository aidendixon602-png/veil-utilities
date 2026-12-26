"""Profile text for `.roblox verify` comes from Open Cloud, fresh each time, with the key sent only as a header."""
from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import patch

import aiohttp
import pytest

from core import roblox_verify
from core.utils import UserError

KEY = "test-open-cloud-key-do-not-log"


class FakeContent:
    def __init__(self, body: bytes):
        self._body = body

    async def iter_chunked(self, _size):
        yield self._body


class FakeSession:
    """Records every request and answers with a scripted status and body."""

    def __init__(self, status=200, body=b"{}", error=None):
        self.status, self.body, self.error = status, body, error
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))

        @asynccontextmanager
        async def cm():
            if self.error is not None:
                raise self.error
            yield SimpleNamespace(status=self.status, content=FakeContent(self.body))
        return cm()


def run(coro):
    return asyncio.run(coro)


def configured(key=KEY):
    """Settings are frozen, so swap the module's settings name for a copy that has the key."""
    return patch.object(roblox_verify, "settings", dataclasses.replace(roblox_verify.settings,
                                                                      roblox_open_cloud_api_key=key))


def test_reads_about_from_open_cloud_and_sends_the_key_only_in_the_header():
    session = FakeSession(body=json.dumps({"name": "DelayGlock", "about": "hi veil-eebc6614 there"}).encode())
    with configured():
        name, about = run(roblox_verify.profile_text(session, 1318426283))
    assert (name, about) == ("DelayGlock", "hi veil-eebc6614 there")
    url, kwargs = session.calls[0]
    assert url == "https://apis.roblox.com/cloud/v2/users/1318426283"
    assert kwargs["headers"] == {"x-api-key": KEY}
    assert KEY not in url, "the key must never be part of the URL"
    assert kwargs["allow_redirects"] is False


def test_a_profile_without_about_gives_empty_text_not_an_error():
    session = FakeSession(body=b'{"name": "DelayGlock"}')
    with configured():
        assert run(roblox_verify.profile_text(session, 1)) == ("DelayGlock", "")


def test_each_call_goes_to_roblox_again_so_a_fresh_save_is_seen():
    session = FakeSession(body=b'{"name": "a", "about": ""}')
    with configured():
        run(roblox_verify.profile_text(session, 1))
        session.body = b'{"name": "a", "about": "veil-aaaaaaaa"}'
        assert run(roblox_verify.profile_text(session, 1)) == ("a", "veil-aaaaaaaa")
    assert len(session.calls) == 2


@pytest.mark.parametrize("status,match", [
    (429, "rate-limiting"),
    (401, "refused the bot's Open Cloud key"),
    (403, "refused the bot's Open Cloud key"),
    (404, "couldn't find that user"),
    (500, "returned an error \\(500\\)"),
])
def test_failed_requests_say_why_instead_of_couldnt_find_the_code(status, match):
    with configured(), pytest.raises(UserError, match=match):
        run(roblox_verify.profile_text(FakeSession(status=status), 1))


def test_network_failure_and_timeouts_have_their_own_message():
    with configured(), pytest.raises(UserError, match="didn't respond"):
        run(roblox_verify.profile_text(FakeSession(error=asyncio.TimeoutError()), 1))
    with configured(), pytest.raises(UserError, match="didn't respond"):
        run(roblox_verify.profile_text(FakeSession(error=aiohttp.ClientConnectionError()), 1))


def test_missing_key_is_reported_before_any_request_is_sent():
    session = FakeSession()
    with configured(None), pytest.raises(UserError, match="ROBLOX_OPEN_CLOUD_API_KEY"):
        run(roblox_verify.profile_text(session, 1))
    assert session.calls == []


def test_unreadable_body_is_reported():
    with configured(), pytest.raises(UserError, match="couldn't read"):
        run(roblox_verify.profile_text(FakeSession(body=b"<html>"), 1))


def test_the_key_never_appears_in_logs(caplog):
    session = FakeSession(body=b'{"name": "a", "about": "x"}')
    caplog.set_level(logging.INFO, logger="core.roblox_verify")
    with configured():
        run(roblox_verify.profile_text(session, 1))
    assert KEY not in caplog.text
