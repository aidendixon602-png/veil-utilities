"""Stream-friendly Python logging for terminals, hosting panels and rotating files.

This module and its imports use only the standard library: main.py installs the
stdout handler before checking third-party dependencies or loading configuration.
There are no cursor controls, animated status lines or terminal-width assumptions.
"""
from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import os
import re
import sys
import time
from typing import TYPE_CHECKING

from core import redact

if TYPE_CHECKING:
    from core.config import Settings

_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def _safe_text(text: object) -> str:
    # Redact before escaping so control characters inside a known secret cannot
    # make that secret miss the redaction pass. Never execute embedded ANSI/OSC.
    return _CONTROLS.sub(lambda m: ascii(m.group(0))[1:-1], redact.scrub(text))


def color_enabled(mode: str | None = None, stream=None) -> bool:
    """Auto-detect terminals; LOG_COLOR=1 explicitly supports ANSI-capable panels."""
    mode = (mode or os.environ.get("LOG_COLOR", "auto")).strip().lower()
    if "NO_COLOR" in os.environ:
        return False
    if mode in {"0", "false", "no", "off"}:
        return False
    if mode in {"1", "true", "yes", "on"}:
        return True
    stream = sys.stdout if stream is None else stream
    return os.environ.get("TERM") != "dumb" and bool(getattr(stream, "isatty", lambda: False)())


class ConsoleFormatter(logging.Formatter):
    """UTC timestamp | level | full logger name | safe, untruncated message.

    Both destinations use this formatter. Only console level badges may contain
    generated ANSI colors; files and non-TTY panels remain plain by default.
    Continuation lines are indented so user-controlled text cannot forge entries.
    LogRecord exception caches are not mutated between the console and file pass.
    """

    LEVEL_COLORS = {
        "DEBUG": "\x1b[90m",
        "INFO": "\x1b[32m",
        "WARNING": "\x1b[33m",
        "ERROR": "\x1b[31m",
        "CRITICAL": "\x1b[1;31m",
    }
    RESET = "\x1b[0m"

    def __init__(self, color: bool = False):
        super().__init__()
        self.color = color

    def format(self, record: logging.LogRecord) -> str:
        message = record.getMessage()
        if record.exc_info:
            message += "\n" + self.formatException(record.exc_info)
        elif record.exc_text:
            message += "\n" + record.exc_text
        if record.stack_info:
            message += "\n" + self.formatStack(record.stack_info)
        message = "\n    ".join(_safe_text(message).splitlines())
        name = _safe_text(record.name).replace("\n", r"\n")
        level = _safe_text(record.levelname).replace("\n", r"\n")
        badge = f"{level:<8}"
        if self.color and record.levelname in self.LEVEL_COLORS:
            badge = f"{self.LEVEL_COLORS[record.levelname]}{badge}{self.RESET}"
        when = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(record.created))
        return f"{when}Z | {badge} | {name} | {message}"


class _SafeHandlerErrors:
    def handleError(self, record: logging.LogRecord) -> None:
        # logging.Handler's default diagnostic dumps record.msg/args verbatim to
        # stderr when formatting or I/O fails, bypassing our redaction entirely.
        # Never recurse through logging or echo that record in the fallback.
        try:
            when = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
            sys.stderr.write(f"{when}Z | ERROR    | veil.console | Log output failed; original record withheld. "
                             "Check the logging call and output storage.\n")
            sys.stderr.flush()
        except Exception:
            pass


class FlushingStreamHandler(_SafeHandlerErrors, logging.StreamHandler):
    """StreamHandler already flushes each record, including on non-TTY panels."""


class SafeRotatingFileHandler(_SafeHandlerErrors, RotatingFileHandler):
    """Rotating file with the same safe fallback as stdout on format/write failure."""


def configure_logging(settings: Settings | None = None):
    """Install stdout logging, then optionally the configured rotating log file.

    Opening the file precedes replacement of the existing handler, so startup can
    still report a bad LOG_FILE path to the bootstrap stdout handler. The entry
    point owns logging and intentionally replaces preconfigured root handlers.
    """
    level = settings.log_level if settings is not None else "INFO"
    color = settings.log_color if settings is not None else None
    console = FlushingStreamHandler(sys.stdout)
    console.setFormatter(ConsoleFormatter(color=color_enabled(color)))
    handlers: list[logging.Handler] = [console]
    logfile = None
    if settings is not None:
        logfile = SafeRotatingFileHandler(settings.log_file, maxBytes=5_000_000, backupCount=3, encoding="utf-8")
        logfile.setFormatter(ConsoleFormatter(color=False))
        handlers.append(logfile)
    logging.basicConfig(level=level, handlers=handlers, force=True)
    # Keep library protocol/debug chatter out even when application DEBUG is on.
    logging.getLogger("discord").setLevel(logging.WARNING)
    logging.getLogger("wavelink").setLevel(logging.WARNING)
    logging.getLogger("wavelink.websocket").setLevel(logging.ERROR)
    return console, logfile
