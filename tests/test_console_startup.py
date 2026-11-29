"""Offline checks for hosting-panel output; never log in or sync the checkout."""
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _env(tmp_path):
    env = dict(os.environ)
    env.update(AUTO_SYNC_GIT="0", DISCORD_TOKEN="test-token-not-real", LOG_COLOR="0", LOG_LEVEL="INFO",
               CONSOLE_HEARTBEAT="false", LOG_FILE=str(tmp_path / "veil.log"))
    env.pop("VEIL_SYNCED", None)
    return env


def _script(tmp_path, script, env=None):
    code = ("import runpy; m = runpy.run_path(" + repr(str(ROOT / "main.py")) + ", run_name='offline_test'); "
            + script)
    return subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=env or _env(tmp_path),
                          capture_output=True, text=True, encoding="utf-8", timeout=30)


def test_entry_point_prints_before_import_failure(tmp_path):
    # -S removes site-packages, so the dependency checks fail without network access.
    result = subprocess.run([sys.executable, "-S", str(ROOT / "main.py")], cwd=tmp_path,
                            env=_env(tmp_path), capture_output=True, text=True, timeout=20)
    assert result.returncode != 0
    assert re.match(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\dZ \| INFO +\| veil \| Starting Veil Utilities", result.stdout)
    assert "CRITICAL | veil | Dependency check failed" in result.stdout
    assert "Missing Python packages" in result.stdout
    assert "Traceback" not in result.stdout + result.stderr
    assert "test-token-not-real" not in result.stdout + result.stderr


def test_application_logs_go_to_stdout_and_rotating_file(tmp_path):
    # Import without running main(): no Discord session or database is opened.
    result = _script(tmp_path, "m['log'].info('console-check-message')")
    assert result.returncode == 0, result.stderr
    assert "Starting Veil Utilities" in result.stdout
    assert "Startup Git sync disabled" in result.stdout
    assert "periodic status=off" in result.stdout
    assert "console-check-message" in result.stdout
    assert "console-check-message" not in result.stderr
    assert "console-check-message" in (tmp_path / "veil.log").read_text()
    assert "test-token-not-real" not in result.stdout + result.stderr


def test_unwritable_log_path_is_reported_on_stdout(tmp_path):
    env = _env(tmp_path)
    env["LOG_FILE"] = str(tmp_path / "missing-directory" / "veil.log")
    result = _script(tmp_path, "", env)
    assert result.returncode == 1
    assert "CRITICAL | veil | Cannot open the log file" in result.stdout
    assert "Traceback" not in result.stdout + result.stderr
    assert "test-token-not-real" not in result.stdout + result.stderr


def test_application_logs_survive_preconfigured_root_logger(tmp_path):
    # Reproduce a host or library installing a WARNING-only root handler before Veil starts.
    code = ("import logging, runpy; logging.basicConfig(level=logging.WARNING); "
            "m = runpy.run_path(" + repr(str(ROOT / "main.py")) + ", run_name='offline_test'); "
            "m['log'].info('console-after-preconfigured-root'); m['log'].warning('warning-once')")
    result = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=_env(tmp_path),
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert "console-after-preconfigured-root" in result.stdout
    assert result.stdout.count("warning-once") == 1
    assert "console-after-preconfigured-root" in (tmp_path / "veil.log").read_text()
    assert "test-token-not-real" not in result.stdout + result.stderr


def test_non_tty_stdout_is_line_buffered_plain_utf8_by_default(tmp_path):
    env = _env(tmp_path)
    env["LC_ALL"] = "C"
    env.pop("LOG_COLOR")  # automatic color is off for a captured hosting-panel stream
    result = _script(tmp_path, "import sys; m['log'].info('live-panel-line · café'); "
                     "assert sys.stdout.line_buffering or sys.stdout.write_through", env)
    assert result.returncode == 0, result.stderr
    assert "live-panel-line · café" in result.stdout
    assert "\x1b" not in result.stdout
    assert "test-token-not-real" not in result.stdout + result.stderr


@pytest.mark.parametrize("level,visible", [("INFO", False), ("DEBUG", True), ("WARNING", False)])
def test_validated_application_level_controls_both_outputs(tmp_path, level, visible):
    env = _env(tmp_path)
    env["LOG_LEVEL"] = level
    result = _script(tmp_path, "import logging; m['log'].debug('application-debug-message'); "
                     "logging.getLogger('discord.gateway').debug('library-protocol-secret'); "
                     "m['log'].warning('operator-warning')", env)
    assert result.returncode == 0, result.stderr
    logfile = (tmp_path / "veil.log").read_text()
    assert ("application-debug-message" in result.stdout) is visible
    assert ("application-debug-message" in logfile) is visible
    assert "library-protocol-secret" not in result.stdout + logfile
    assert "operator-warning" in result.stdout and "operator-warning" in logfile


def test_unknown_log_settings_fail_clearly_without_showing_token(tmp_path):
    env = _env(tmp_path)
    env.update(LOG_LEVEL="invalid", CONSOLE_HEARTBEAT="invalid")
    result = _script(tmp_path, "", env)
    assert result.returncode == 1
    assert "LOG_LEVEL must be" in result.stdout and "CONSOLE_HEARTBEAT must be" in result.stdout
    assert "test-token-not-real" not in result.stdout + result.stderr


def test_all_log_destinations_redact_messages_exceptions_and_stack_info(tmp_path):
    env = _env(tmp_path)
    env["SERVICE_API_KEY"] = "offline-placeholder-service-secret"
    script = """import logging, os
secret = os.environ['SERVICE_API_KEY']
try:
    raise ValueError('upstream failure ' + secret)
except ValueError:
    logging.getLogger('thirdparty.worker').exception('request %s', secret, stack_info=True)
"""
    result = _script(tmp_path, script, env)
    assert result.returncode == 0, result.stderr
    logfile = (tmp_path / "veil.log").read_text()
    for text in (result.stdout, logfile):
        assert env["SERVICE_API_KEY"] not in text
        assert "[hidden]" in text and "ValueError: upstream failure" in text
        assert "thirdparty.worker" in text and "Stack (most recent call last):" in text
    assert "\x1b" not in logfile


def test_malformed_log_call_cannot_leak_its_arguments_through_logging_fallback(tmp_path):
    result = _script(tmp_path, "m['log'].info('bad numeric placeholder %d', 'unconfigured-private-argument')")
    assert result.returncode == 0
    assert "Log output failed; original record withheld" in result.stderr
    logfile = (tmp_path / "veil.log").read_text()
    assert "unconfigured-private-argument" not in result.stdout + result.stderr + logfile
    assert "--- Logging error ---" not in result.stderr
