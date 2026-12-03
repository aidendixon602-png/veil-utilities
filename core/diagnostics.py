"""Console diagnostics, brand banner, and logging formatter for Veil Utilities."""
from __future__ import annotations

import math
import os
import platform
import sys
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from core.console import ConsoleFormatter  # noqa: F401 — compatibility for existing imports

if TYPE_CHECKING:
    from core.bot import Veil
    from core.config import Settings

VERSION = "1.1.0"


def health_dot(value: float | None, *, warn: float, bad: float) -> str:
    """🟢 / 🟡 / 🔴 for a lower-is-better number, ⚪ when it can't be measured.

    Written as explicit checks rather than a chained conditional so a None value can never be
    compared to a number."""
    if value is None:
        return "⚪"
    if value < warn:
        return "🟢"
    if value < bad:
        return "🟡"
    return "🔴"


def memory_usage() -> tuple[float | None, float | None]:
    """(current, peak) resident memory in MB, either of which may be None when it can't be measured.

    psutil gives the live footprint; without it `resource` only reports the peak, so current stays None
    rather than pretending the peak is what the process is using right now."""
    try:
        import psutil  # optional
        info = psutil.Process().memory_info()
        return info.rss / 1_048_576, max(info.rss, getattr(info, "peak_wset", 0) or 0) / 1_048_576
    except (ImportError, OSError, AttributeError):
        pass
    try:
        import resource
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return None, rss / (1_048_576 if sys.platform == "darwin" else 1024)
    except (ImportError, AttributeError):
        return None, None


def memory_mb() -> str:
    """One-line memory reading: useful in a console line or a single embed field."""
    current, peak = memory_usage()
    if current is not None:
        return f"{current:.0f} MB" + (f" (peak {peak:.0f} MB)" if peak else "")
    if peak is not None:
        return f"{peak:.0f} MB peak"
    return "—"


def render_startup_banner(color: bool = True) -> str:
    """Render the Veil brand ASCII banner with version and tagline."""
    crimson = "\x1b[38;5;198m" if color else ""
    pink = "\x1b[38;5;212m" if color else ""
    bold = "\x1b[1m" if color else ""
    dim = "\x1b[2m" if color else ""
    reset = "\x1b[0m" if color else ""

    lines = [
        f"{crimson}  ██▒   █▓▓█████  ██▓ ██▓{reset}",
        f"{crimson} ▓██░   █▒▓█   ▀ ▓██▒▓██▒{reset}",
        f"{pink}  ▓██  █▒░▒███   ▒██▒▒██░{reset}",
        f"{pink}   ▒██ █░░▒▓█  ▄ ░██░▒██░{reset}",
        f"{pink}    ▒▀█░  ░▒████▒░██░░██████▒{reset}   {bold}VEIL UTILITIES{reset} {dim}v{VERSION}{reset}",
        f"                               {dim}Professional Discord Administration & Security{reset}",
    ]
    return "\n".join(lines)


def format_box(title: str, items: list[tuple[str, str]], width: int = 70, color: bool = True) -> str:
    """Format diagnostic items inside a sleek unicode bordered card."""
    crimson = "\x1b[38;5;198m" if color else ""
    cyan = "\x1b[38;5;39m" if color else ""
    bold = "\x1b[1m" if color else ""
    dim = "\x1b[2m" if color else ""
    reset = "\x1b[0m" if color else ""

    top_bar_len = max(2, width - len(title) - 6)
    top_border = f"{dim}╭──{reset} {bold}{crimson}{title}{reset} {dim}{'─' * top_bar_len}╮{reset}"
    bot_border = f"{dim}╰{'─' * (width - 2)}╯{reset}"

    lines = [top_border]
    for label, val in items:
        content_visual = f"  • {label:<18} {val}"
        max_content = width - 4
        if len(content_visual) > max_content:
            max_val = max(10, max_content - 22)
            val = val[:max_val] + "…"
            content_visual = f"  • {label:<18} {val}"
        pad = max(0, width - 4 - len(content_visual))
        line = f"{dim}│{reset}  • {cyan}{label:<18}{reset} {val}{' ' * pad} {dim}│{reset}"
        lines.append(line)
    lines.append(bot_border)
    return "\n".join(lines)


def _commit_text() -> str:
    """The commit this folder is on, so the startup banner shows which code is running."""
    try:
        from core import gitinfo
        snap = gitinfo.snapshot(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    except Exception:
        return "unknown"
    if not snap.sha:
        return "unknown (not a git checkout)"
    return f"{snap.short} · {snap.subject[:60]}" if snap.subject else snap.short


def get_system_diagnostics(settings: Settings) -> list[tuple[str, str]]:
    """Gather environment and configuration diagnostics for startup."""
    import discord

    from core.db import is_postgres_url

    db_url = getattr(settings, "database_url", None)
    if is_postgres_url(db_url):
        try:
            parsed = urlparse(db_url)
            host = parsed.hostname or "localhost"
            port = f":{parsed.port}" if parsed.port else ""
            db_engine = f"PostgreSQL ({host}{port}{parsed.path})"
        except Exception:
            db_engine = "PostgreSQL (configured)"
    else:
        # unset, or a URL the factory doesn't recognise: say the file that is really used, not a guess
        db_engine = f"SQLite ({settings.db_path}) [WAL Mode]"
        if db_url:
            db_engine += " · DATABASE_URL isn't a postgresql:// address, so it is ignored"

    dash_status = (f"Configured on port {settings.dashboard_port} (not started yet)"
                   if settings.dashboard_enabled else "Disabled")
    music_status = "Lavalink (Public Nodes)" if settings.music_enabled else "Disabled"
    ai_status = f"{settings.ai_model or 'Auto'} ({'Key Set' if settings.ai_api_key else 'Public Tier'})"

    diag = [
        ("Bot Runtime:", f"Python {platform.python_version()} ({platform.system()} {platform.machine()})"),
        ("Running Commit:", _commit_text()),
        ("Discord API:", f"discord.py v{discord.__version__}"),
        ("Command Prefix:", f"{settings.prefix} (Default)"),
        ("Bot Developers:", f"{len(settings.owner_ids)} authorized developer(s)" if settings.owner_ids
                            else "found automatically from your Discord application"),
        ("Database Engine:", db_engine),
        ("Web Dashboard:", dash_status),
        ("Music Subsystem:", music_status),
        ("Antinuke Shield:", f"Enabled per server; developer alerts {'on' if settings.antinuke_dev_alerts else 'off'}"),
        ("AI Subsystem:", ai_status),
    ]
    if getattr(settings, "proxy", None):
        diag.append(("Network Proxy:", "Configured (Active)"))
    from core.memlimit import container_memory_limit_mb
    container_limit_mb = container_memory_limit_mb()
    if container_limit_mb is not None:
        diag.append(("Memory Limit:", f"{container_limit_mb} MB (container) — LOW_MEMORY "
                                      f"{'on' if settings.low_memory else 'off'}, using {memory_mb()} now"))
    return diag


def gateway_latency(bot) -> str:
    """No samples, NaN and infinity mean unavailable, never a false 0ms or a crash."""
    latency = getattr(bot, "latency", None)
    if not isinstance(latency, (int, float)) or not math.isfinite(latency) or latency < 0:
        return "unavailable"
    return f"{latency * 1000:.0f}ms"


def get_ready_diagnostics(bot: Veil) -> list[tuple[str, str]]:
    """Read-only startup facts, without claiming that per-server protections are armed.

    These are streamable log rows, not a fixed-width card: account IDs and URLs
    must never be cut off. No database/network requests are made by this summary;
    database status describes the adapter's initialized/open lifecycle, not a SQL probe.
    """
    import discord

    commands_total = sum(1 for _ in bot.walk_commands())
    total_members = sum(g.member_count or 0 for g in bot.guilds)
    shard_count = getattr(bot, "shard_count", None)
    shards = f"{shard_count} shard(s)" if shard_count else "auto-sharded"
    bot_user = f"{bot.user} (ID: {bot.user.id})" if bot.user else "Veil Utilities (account unavailable)"
    dashboard = getattr(bot, "dashboard", None)
    dash_status = getattr(bot, "_dashboard_status", None) or "Not running"
    if dashboard:
        where = getattr(dashboard, "public_url", None) or f"{dashboard.host}:{dashboard.port}"
        connection = ("ngrok connected; login not verified" if getattr(bot, "dashboard_tunnel", None)
                      else "backend listening; public reachability not verified")
        dash_status = f"{where} ({connection})"
    antinuke = "loaded" if bot.get_cog("Antinuke") is not None else "NOT LOADED"
    db = getattr(bot, "db", None)
    database = "connected" if getattr(db, "is_connected", False) else "not connected"

    return [
        ("Bot Account:", bot_user),
        ("Loaded Commit:", str(getattr(bot, "loaded_commit", "") or "unknown")[:12]),
        ("Runtime:", f"Veil v{VERSION} | Python {platform.python_version()} | discord.py {discord.__version__}"),
        ("Gateway Latency:", f"{gateway_latency(bot)} | {shards}"),
        ("Guilds Served:", f"{len(bot.guilds)} servers"),
        ("Total Members:", f"{total_members:,} reported members (not unique users)"),
        ("Loaded Commands:", f"{commands_total} commands across {len(bot.cogs)} modules"),
        ("Database:", database),
        ("Web Dashboard:", dash_status),
        ("Music:", dict(service_health(bot))["Music"]),
        ("Default Prefix:", f"{bot.default_prefix} (Help: {bot.default_prefix}help)"),
        ("Security Status:", f"Antinuke {antinuke}; enablement and permissions are per server"),
    ]


def service_health(bot) -> list[tuple[str, str]]:
    """Local service observations, never a claim of end-to-end reachability."""
    dashboard = getattr(bot, "dashboard", None)
    dashboard_status = "not running"
    if dashboard is not None:
        dashboard_status = ("backend listening; tunnel connected; OAuth unverified"
                            if getattr(bot, "dashboard_tunnel", None)
                            else "backend listening; public reachability unverified")
    try:
        import wavelink
        nodes = list(wavelink.Pool.nodes.values())
        online = sum(node.status is wavelink.NodeStatus.CONNECTED for node in nodes)
        music = f"{online}/{len(nodes)} registered nodes connected" if nodes else "no nodes registered"
    except Exception:
        music = "status unavailable"
    return [("Dashboard", dashboard_status), ("Music", music)]
