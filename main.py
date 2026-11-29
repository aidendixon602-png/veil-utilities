"""veil utilities — entry point."""
import asyncio
import logging
import os
import sys
import time

# Force unbuffered, UTF-8 line-through output immediately so non-TTY hosting panels
# (Wispbyte / Pterodactyl) stream console lines right away even without `python -u`.
for _stream in (sys.stdout, sys.stderr):
    _reconfigure = getattr(_stream, "reconfigure", None)
    if callable(_reconfigure):
        try:
            _reconfigure(encoding="utf-8", errors="replace", line_buffering=True, write_through=True)
        except Exception:
            pass

# Run from the bot's own folder no matter how it was started (e.g. `python veil-utilities/main.py` on a host),
# so .env, veil.db, veil.log and the cogs are always found in the same place.
ROOT = os.path.dirname(os.path.abspath(__file__))
os.chdir(ROOT)
sys.path.insert(0, ROOT)

# This is standard-library-only and must not initialize settings before .env is loaded.
# Flush the first line before dependency imports so panels show a stalled/failed boot.
from core.console import configure_logging  # noqa: E402

configure_logging()
log = logging.getLogger("veil")
log.info("Starting Veil Utilities (Python %s); checking dependencies", sys.version.split()[0])

# import name -> pip package name (they differ for some, e.g. `dotenv` is installed as `python-dotenv`)
REQUIRED = {"discord": "discord.py", "aiosqlite": "aiosqlite", "aiohttp": "aiohttp", "PIL": "Pillow",
            "regex": "regex"}
# Use real imports, not find_spec: a package can be installed yet unloadable on the running Python.
# On 3.13+ `import discord` dies with "No module named 'audioop'" (the stdlib module was removed;
# audioop-lts in requirements.txt brings it back). find_spec can't see that and the boot crashed with
# a raw traceback — on hosting consoles that's reported as "the bot doesn't start" with no usable error.
missing: list[str] = []
broken: list[str] = []
audioop_hint = False
for module, package in REQUIRED.items():
    try:
        __import__(module)
    except ModuleNotFoundError as error:
        if error.name == module.split(".")[0]:
            missing.append(package)  # the package itself isn't installed
        else:
            broken.append(f"{package} ({error})")  # installed, but something inside it won't load
            audioop_hint = audioop_hint or error.name == "audioop"
    except Exception as error:  # e.g. a compiled wheel built for a different Python or CPU
        broken.append(f"{package} ({type(error).__name__}: {error})")

if missing or broken:
    lines = []
    if missing:
        lines.append("Missing Python packages: " + ", ".join(missing))
    if broken:
        lines.append("Installed packages that won't load on this Python: " + ", ".join(broken))
    lines.append("Install them with:  python -m pip install -r requirements.txt")
    lines.append("(On a hosting panel, add them to the 'Additional Python Packages' field.)")
    if audioop_hint:
        lines.append("Hint: 'audioop' was removed in Python 3.13 — add audioop-lts to the packages "
                     "(already in requirements.txt) or switch the server to Python 3.11/3.12.")
    log.critical("Dependency check failed:\n%s", "\n".join(lines))
    raise SystemExit(1)
log.info("Dependencies ready")


def load_env_file(path: str) -> None:
    """Read KEY=VALUE lines from .env. Uses python-dotenv when installed, otherwise a small built-in parser,
    so a host that fails to install python-dotenv can still start the bot. Real environment variables win."""
    if not os.path.exists(path):
        return
    try:
        from dotenv import load_dotenv
    except ImportError:
        with open(path, encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.removeprefix("export ").partition("=")
                key, value = key.strip(), value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                    value = value[1:-1]
                os.environ.setdefault(key, value)
    else:
        load_dotenv(path)


def auto_sync_git() -> None:
    """Pull GitHub's main on boot and say what happened, so a host never quietly keeps running old code."""
    already_synced = os.environ.pop("VEIL_SYNCED", None) == "1"  # set by the re-exec below, once per boot
    if already_synced:
        return
    if os.environ.get("AUTO_SYNC_GIT", "1") == "0":
        log.info("Startup Git sync disabled (AUTO_SYNC_GIT=0); using the files on disk")
        return
    try:
        from core import gitinfo
        if not os.path.exists(os.path.join(ROOT, ".git")):
            log.warning("Startup Git sync skipped: not a Git checkout. Configure the repository in the host panel "
                        "or upload updated files manually.")
            return
        before = gitinfo.snapshot(ROOT)
        log.info("Startup Git sync: checking origin/main")
        if before.edited:
            patch = os.path.join(ROOT, time.strftime("local-edits-%Y%m%d-%H%M%S.patch"))
            try:
                diff = gitinfo._git(ROOT, "diff", "HEAD").stdout
                with open(patch, "w", encoding="utf-8") as f:
                    f.write(diff)
                log.warning("Startup Git sync: saved %d edited file(s) to %s before syncing", before.edited, os.path.basename(patch))
            except Exception:
                log.warning("Startup Git sync skipped: %d edited file(s) could not be backed up; "
                            "use AUTO_SYNC_GIT=0 for controlled deployments", before.edited)
                return
        result = gitinfo.pull(ROOT)
        if not result.ok:
            log.error("Startup Git sync failed: %s", result.error)
        elif result.updated:
            log.info("Startup Git sync: updated %s -> %s (%s)", result.old[:7], result.new[:7], result.subject)
            if result.changed is None or "main.py" in result.changed:
                os.environ["VEIL_SYNCED"] = "1"  # main.py itself changed: start again so the new one runs
                try:
                    sys.stdout.flush()
                    os.execv(sys.executable, [sys.executable, os.path.join(ROOT, "main.py"), *sys.argv[1:]])
                except OSError:
                    os.environ.pop("VEIL_SYNCED", None)
        else:
            log.info("Startup Git sync: current at %s (%s)", result.new[:7], result.subject)
    except Exception as e:
        log.error("Startup Git sync error: %s", e)
    finally:
        # drop the copies loaded for the sync so the bot imports whatever is on disk now
        for name in [m for m in sys.modules if m == "core" or m.startswith("core.")]:
            del sys.modules[name]


log.info("Loading startup configuration")
load_env_file(os.path.join(ROOT, ".env"))
auto_sync_git()

from core.config import ConfigError  # noqa: E402  (must load after .env)

try:
    from core.config import settings  # noqa: E402
    settings.require_runtime()
except ConfigError as error:
    log.critical("%s\nFix the host environment or .env (see .env.example), then restart.", error)
    raise SystemExit(1) from None

from core.bot import INTENT_HELP, Veil, intent_plans  # noqa: E402
# Re-import after startup sync, which may have replaced core/ on disk.
from core.console import configure_logging  # noqa: E402, F811
from core.diagnostics import render_startup_banner  # noqa: E402, F401 — developer/tooling compatibility

try:
    console, logfile = configure_logging(settings)
except (OSError, ValueError):
    log.critical("Cannot open the log file; check LOG_FILE and its directory permissions.")
    raise SystemExit(1) from None
log.info("Configuration validated | level=%s | periodic status=%s", settings.log_level,
         "every 5 minutes" if settings.console_heartbeat else "off")

from core import netcalm  # noqa: E402
netcalm.install()  # reconnect within a minute of the network coming back, one log line per failed attempt


async def run_bot(show_banner: bool = True) -> bool:
    """Run one bot session. Returns True if an in-process restart was requested, False if exiting."""
    import socket
    import aiohttp
    import discord

    if show_banner:
        log.info("Connecting to Discord Gateway (auto-sharded; privileged-intent fallbacks available)")

    # socket.has_ipv6 only means Python supports IPv6, not that this host has a working IPv6 route.
    # A proxy selects its own route, so trying the same proxy a second time cannot switch families.
    families_to_try = [socket.AF_INET]
    if socket.has_ipv6 and not settings.proxy:
        families_to_try.append(socket.AF_INET6)

    last_429 = None
    last_network_error = None
    for family in families_to_try:
        family_name = "IPv4" if family == socket.AF_INET else "IPv6"
        for intents, warning in intent_plans():
            if warning:
                log.warning("Discord refused a privileged intent. %s %s", warning, INTENT_HELP)
            try:
                conn = None
                if not settings.proxy:
                    try:
                        conn = aiohttp.TCPConnector(limit=0, family=family)
                    except Exception:
                        conn = None
                bot = Veil(intents=intents, connector=conn)
                bot._restart_requested = False
                async with bot:
                    await bot.start(settings.discord_token)
                return getattr(bot, "_restart_requested", False)
            except discord.PrivilegedIntentsRequired:
                continue
            except discord.HTTPException as err:
                if getattr(err, "status", None) == 429:
                    last_429 = err
                    log.warning("%s route received Discord 429 rate limit.", family_name)
                    break
                raise
            except discord.LoginFailure:
                log.critical("Discord rejected DISCORD_TOKEN. Reset the bot token in the Discord Developer Portal, "
                             "update the host's private environment or .env, then restart.")
                raise SystemExit(1) from None
            except (aiohttp.ClientConnectionError, asyncio.TimeoutError, discord.GatewayNotFound) as err:
                last_network_error = err
                log.warning("%s route could not connect to Discord: %s", family_name, netcalm.describe(err))
                break

    # Preserve a rate limit from the first route even if the fallback cannot resolve/connect.
    if last_429 is not None:
        raise last_429
    if last_network_error is not None:
        raise last_network_error
    log.critical("Discord refused every intent combination. %s", INTENT_HELP)
    raise SystemExit(1)


def restart_process() -> None:
    """Replace this process with a fresh `python main.py`, so every module (core/ included) is loaded from disk.

    An in-process restart reuses modules that are already imported, so after an update it would mix old core
    code with new cogs. Only returns if the exec failed; the caller then falls back to an in-process restart.
    """
    for handler in logging.getLogger().handlers:
        try:
            handler.flush()
        except Exception:
            pass
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        os.execv(sys.executable, [sys.executable, os.path.join(ROOT, "main.py"), *sys.argv[1:]])
    except OSError as e:
        log.warning("Couldn't start a fresh process (%s); restarting in-process instead", e)


def main() -> None:
    rate_limit_backoff = 60
    first_boot = True
    while True:
        try:
            should_restart = asyncio.run(run_bot(show_banner=first_boot))
            if not should_restart:
                # A normal return also follows an intentional developer shutdown.
                # Do not invent a Discord outage, duplicate instance or OOM diagnosis.
                log.info("Bot session closed; exiting")
                break
            log.info("Restart requested; starting a fresh process")
            restart_process()
            time.sleep(1)
            rate_limit_backoff = 60
            first_boot = True
        except KeyboardInterrupt:
            log.info("Stopped on request (panel stop button or Ctrl+C); exiting.")
            break
        except Exception as exc:
            import aiohttp
            import discord

            is_429 = False
            curr = exc
            while curr:
                if isinstance(curr, discord.HTTPException) and getattr(curr, "status", None) == 429:
                    is_429 = True
                    break
                curr = getattr(curr, "__cause__", None) or getattr(curr, "__context__", None)

            if not is_429 and ("429" in str(exc) and "global rate limits" in str(exc)):
                is_429 = True

            is_network_error = isinstance(
                exc, (aiohttp.ClientConnectionError, asyncio.TimeoutError, discord.GatewayNotFound)
            )
            if is_429 or is_network_error:
                first_boot = False
                if is_429:
                    log.warning("Discord returned HTTP 429. The hosting IP may be rate-limited; "
                                "a shared hosting IP can be affected by other users.")
                else:
                    log.warning("Unable to connect to Discord: %s", netcalm.describe(exc))
                log.warning("Keeping the process alive; retrying in %ds. If this persists, "
                            "contact your host about Discord connectivity or rate limits.", rate_limit_backoff)
                time.sleep(rate_limit_backoff)
                rate_limit_backoff = min(300, rate_limit_backoff + 60)
                continue

            log.exception("Unexpected error in main loop; exiting with failure status")
            raise SystemExit(1) from None


if __name__ == "__main__":
    main()
