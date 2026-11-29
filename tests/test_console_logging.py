"""Safe, readable logging without a terminal or a live Discord connection."""
import asyncio
import logging
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import core.bot as bot_module
from core.bot import Veil
from core.config import ConfigError, Settings
from core.console import ConsoleFormatter, color_enabled
from core.db import Database
from core.diagnostics import gateway_latency, get_ready_diagnostics


def record(message="hello", *, name="veil.gateway", level=logging.INFO, args=(), exc_info=None):
    item = logging.LogRecord(name, level, __file__, 1, message, args, exc_info)
    item.created = 0
    return item


def test_formatter_has_utc_timestamp_full_logger_name_and_untruncated_id():
    message = "Ready as Veil Utilities#8417 (ID: 1563480035493417021) " + "x" * 300
    text = ConsoleFormatter().format(record(message, name="discord.gateway"))
    assert text == "1970-01-01 00:00:00Z | INFO     | discord.gateway | " + message
    assert "\x1b" not in text


@pytest.mark.parametrize("level", [logging.DEBUG, logging.INFO, logging.WARNING, logging.ERROR, logging.CRITICAL])
def test_each_level_has_optional_color_but_plain_text_stays_plain(level):
    item = record(level=level)
    assert logging.getLevelName(level) in ConsoleFormatter().format(item)
    assert "\x1b[" not in ConsoleFormatter(color=False).format(item)
    assert "\x1b[" in ConsoleFormatter(color=True).format(item)


def test_message_exception_and_stack_are_redacted_for_each_handler(monkeypatch):
    secret = "offline-test-service-secret-12345"
    monkeypatch.setenv("SERVICE_API_KEY", secret)
    try:
        raise ValueError("private upstream error " + secret)
    except ValueError:
        info = sys.exc_info()
    item = record("request failed: %s", args=(secret,), exc_info=info)
    item.stack_info = "Stack (most recent call last):\n  " + secret
    for color in (True, False):
        text = ConsoleFormatter(color=color).format(item)
        assert secret not in text and "[hidden]" in text
        assert "ValueError: private upstream error" in text
        assert "Stack (most recent call last):" in text
    assert item.exc_text is None  # one formatter must not poison another handler's cache
    assert item.args == (secret,)


def test_log_content_cannot_clear_the_panel_or_forge_an_unindented_entry():
    text = ConsoleFormatter().format(record("name\x1b[2J\x1b]8;;https://evil.example\x07\r\nFORGED | ok"))
    assert "\x1b" not in text and "\x07" not in text and "\r" not in text
    assert r"\x1b[2J" in text and r"\r" in text
    assert text.splitlines()[1] == "    FORGED | ok"


def test_redaction_of_bootstrap_logs_does_not_initialize_settings(monkeypatch):
    from core import config
    monkeypatch.setattr(config, "_settings", None)
    monkeypatch.delenv("DISCORD_TOKEN", raising=False)
    ConsoleFormatter().format(record("Checking dependencies"))
    assert config._settings is None
    monkeypatch.setenv("DISCORD_TOKEN", "placeholder-loaded-after-first-log")
    config.get_settings().require_runtime()
    assert config._settings.discord_token == "placeholder-loaded-after-first-log"


@pytest.mark.parametrize("tty,mode,expected", [
    (False, "auto", False), (True, "auto", True),
    (False, "1", True), (True, "0", False),
    (False, "true", True), (True, "false", False),
])
def test_color_auto_detection_and_panel_override(monkeypatch, tty, mode, expected):
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm")
    assert color_enabled(mode, SimpleNamespace(isatty=lambda: tty)) is expected


def test_no_color_and_dumb_terminal_are_respected(monkeypatch):
    tty = SimpleNamespace(isatty=lambda: True)
    monkeypatch.setenv("TERM", "dumb")
    monkeypatch.delenv("NO_COLOR", raising=False)
    assert not color_enabled("auto", tty)
    monkeypatch.setenv("NO_COLOR", "")
    assert not color_enabled("1", tty)


def test_monitoring_settings_are_typed_and_quiet_by_default():
    default = Settings.from_env({})
    assert default.log_level == "INFO" and default.log_color == "auto"
    assert default.console_heartbeat is False
    debug = Settings.from_env({"LOG_LEVEL": "debug", "LOG_COLOR": "off", "CONSOLE_HEARTBEAT": "yes"})
    assert debug.log_level == "DEBUG" and debug.log_color == "off" and debug.console_heartbeat is True
    with pytest.raises(ConfigError) as caught:
        Settings.from_env({"LOG_LEVEL": "nonsense", "LOG_COLOR": "purple", "CONSOLE_HEARTBEAT": "maybe"})
    assert len(caught.value.problems) == 3


@pytest.mark.parametrize("latency,expected", [
    (None, "unavailable"), (float("nan"), "unavailable"), (float("inf"), "unavailable"),
    (float("-inf"), "unavailable"), (-1, "unavailable"), ("bad", "unavailable"),
    (0, "0ms"), (0.154, "154ms"),
])
def test_unknown_latency_does_not_crash_or_pretend_to_be_zero(latency, expected):
    assert gateway_latency(SimpleNamespace(latency=latency)) == expected


class Account:
    id = 1563480035493417021

    def __str__(self):
        return "Veil Utilities#8417"


def ready_bot():
    return SimpleNamespace(
        user=Account(), guilds=[SimpleNamespace(member_count=126)], latency=0.154, shard_count=2,
        cogs={"Moderation": object(), "Antinuke": object()}, walk_commands=lambda: iter((1, 2, 3)),
        get_cog=lambda name: object() if name == "Antinuke" else None, default_prefix=",",
        db=Database(":memory:"), update_dynamic_status=AsyncMock(),
        check_restart_notification=AsyncMock(), _ready_logged=False,
    )


def test_ready_summary_is_streamed_once_and_reconnect_does_not_repeat_it(caplog, capsys):
    bot = ready_bot()
    with caplog.at_level(logging.INFO, logger="veil"):
        asyncio.run(Veil.on_ready(bot))
        asyncio.run(Veil.on_ready(bot))
    assert caplog.text.count("Bot Account:") == 1
    assert "ID: 1563480035493417021" in caplog.text
    assert "2 shard(s)" in caplog.text and "154ms" in caplog.text
    assert "Antinuke loaded; enablement and permissions are per server" in caplog.text
    assert "Startup complete" in caplog.text and "Gateway ready again" in caplog.text
    assert "╭" not in capsys.readouterr().out  # no raw printed box or terminal control UI
    assert bot.update_dynamic_status.await_count == 2
    assert bot.check_restart_notification.await_count == 2


@pytest.mark.parametrize("enabled", [False, True])
def test_periodic_status_is_opt_in_without_disabling_presence(monkeypatch, caplog, capsys, enabled):
    bot = ready_bot()
    bot._ready_logged = True
    bot.latency = float("inf")
    monkeypatch.setattr(bot_module, "settings", SimpleNamespace(console_heartbeat=enabled))
    with caplog.at_level(logging.INFO, logger="veil.gateway"):
        asyncio.run(Veil.presence_rotator.coro(bot))
    bot.update_dynamic_status.assert_awaited_once()
    assert ("Status | guilds=1 | reported_members=126 | latency=unavailable" in caplog.text) is enabled
    assert "[veil] Heartbeat" not in capsys.readouterr().out


def test_shard_lifecycle_logs_real_transitions_but_not_shutdown_as_a_fault(caplog):
    bot = SimpleNamespace(_stopping=False, is_closed=lambda: False)

    async def go():
        await Veil.on_shard_connect(bot, 0)
        await Veil.on_shard_ready(bot, 0)
        await Veil.on_shard_disconnect(bot, 0)
        await Veil.on_shard_resumed(bot, 0)
        bot._stopping = True
        await Veil.on_shard_disconnect(bot, 0)

    with caplog.at_level(logging.INFO, logger="veil.gateway"):
        asyncio.run(go())
    lines = [r for r in caplog.records if r.name == "veil.gateway"]
    assert [r.levelno for r in lines] == [logging.INFO, logging.INFO, logging.WARNING, logging.INFO]
    assert "session resumed" in lines[-1].getMessage()


def test_dashboard_and_security_summary_only_claims_observable_states():
    bot = ready_bot()
    bot._dashboard_status = "Unavailable (ngrok tunnel failed)"
    assert dict(get_ready_diagnostics(bot))["Web Dashboard:"] == bot._dashboard_status
    bot.dashboard = SimpleNamespace(public_url="https://dash.example.com")
    bot.dashboard_tunnel = object()
    summary = dict(get_ready_diagnostics(bot))
    assert "ngrok connected; login not verified" in summary["Web Dashboard:"]
    assert "Active" not in summary["Security Status:"]


@pytest.mark.parametrize("destination", ["stream", "file"])
def test_output_write_failure_never_dumps_raw_log_records(tmp_path, capsys, destination):
    import io
    from unittest.mock import MagicMock
    from core.console import FlushingStreamHandler, SafeRotatingFileHandler

    if destination == "file":
        handler = SafeRotatingFileHandler(tmp_path / "test.log", maxBytes=1000, backupCount=1)
    else:
        handler = FlushingStreamHandler(io.StringIO())
    handler.setFormatter(ConsoleFormatter())
    handler.stream.write = MagicMock(side_effect=OSError("private-io-error-content"))
    try:
        handler.emit(record("unconfigured-private-content: %s", args=("private-argument",)))
    finally:
        handler.close()
    output = capsys.readouterr()
    assert "Log output failed; original record withheld" in output.err
    for private in ("unconfigured-private-content", "private-argument", "private-io-error-content"):
        assert private not in output.out + output.err
