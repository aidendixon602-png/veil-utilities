"""Regenerate docs/COMMANDS.md (and the README's command/module badges) from the bot's actual commands.

    python scripts/gen_commands.py           # rewrite docs/COMMANDS.md and the README badges
    python scripts/gen_commands.py --check   # exit 1 if either is out of date (used by the tests)
"""
from __future__ import annotations

import asyncio
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "docs" / "COMMANDS.md"
DEV_OUT = ROOT / "docs" / "DEVELOPER_COMMANDS.md"
README = ROOT / "README.md"
HIDDEN_COGS = {"Owner", "Authorization", "DevTools", "Jishaku"}


def signature(cmd) -> str:
    import inspect

    from discord.ext.commands import Greedy
    parts = []
    for name, param in cmd.clean_params.items():
        if param.kind is inspect.Parameter.VAR_POSITIONAL:
            parts.append(f"[{name}...]")
        elif isinstance(param.annotation, Greedy) or getattr(param.annotation, "__origin__", None) is Greedy:
            parts.append(f"[{name}]..." if param.required else f"[{name}={param.default}]...")
        elif param.required:
            parts.append(f"<{name}>")
        elif param.default is None or param.default is param.empty or param.default == ():
            parts.append(f"[{name}]")
        else:
            parts.append(f"[{name}={param.default}]")
    return " ".join([cmd.qualified_name, *parts])


def perms_of(cmd) -> str:
    perms = set(getattr(cmd.callback, "__veil_perms__", []))
    if any(getattr(check, "__veil_owner_only__", False) for item in (cmd, *cmd.parents) for check in item.checks):
        perms.add("server owner or bot developer")
    # discord.py's own has_permissions / bot_has_permissions checks keep their perms dict in a closure
    for check in cmd.checks:
        if check.__qualname__.split(".")[0] in ("has_permissions", "bot_has_permissions", "has_guild_permissions"):
            for cell in check.__closure__ or ():
                if isinstance(cell.cell_contents, dict):
                    perms.update(k for k, v in cell.cell_contents.items() if v)
    return ", ".join(sorted(p.replace("_", " ") for p in perms))


def slash_signature(cmd) -> str:
    parts = []
    for p in cmd.parameters:
        name = p.name
        if p.choices:
            name += " (" + "|".join(c.name for c in p.choices) + ")"
        parts.append(f"<{name}>" if p.required else f"[{name}]")
    return "/" + " ".join([cmd.qualified_name, *parts])


def slash_perms_of(cmd) -> str:
    checks = list(getattr(cmd, "checks", ()))
    parent = getattr(cmd, "parent", None)
    while parent is not None:
        checks.extend(getattr(parent, "checks", ()))
        parent = getattr(parent, "parent", None)
    if any(getattr(c, "__name__", "") == "_owner_or_dev" for c in checks):
        return "server owner or bot developer"
    if any(getattr(c, "__name__", "") == "_setup_admin" for c in checks):
        return "server owner, bot developer or full staff-access user"
    if cmd.qualified_name in {"appoint", "staff", "unsuspend", "terminate"}:
        return ("server owner, bot developer, full staff-access user or HR management role "
                "(Branch Managers: own branch)")
    return ""


def render(bot) -> str:
    cogs = sorted((c for c in bot.cogs.values() if c.qualified_name not in HIDDEN_COGS), key=lambda c: c.qualified_name)
    total = 0
    body = []
    for cog in cogs:
        cmds = sorted((c for c in cog.walk_commands() if not c.hidden and not any(p.hidden for p in c.parents)),
                      key=lambda c: c.qualified_name)
        if not cmds:
            continue
        total += len(cmds)
        body.append(f"## {getattr(cog, 'emoji', '')} {cog.qualified_name}".replace("##  ", "## "))
        body.append(f"_{(cog.description or '').strip()}_\n")
        body.append("| Command | Description | Permission |")
        body.append("|---|---|---|")
        for c in cmds:
            aliases = f" ({', '.join(c.aliases)})" if c.aliases else ""
            desc = (c.help or c.short_doc or "").strip().split("\n")[0].replace("|", "\\|")
            body.append(f"| `,{signature(c)}`{aliases} | {desc} | {perms_of(c)} |")
        body.append("")
    tree = getattr(bot, "tree", None)
    if tree is not None:
        slash = sorted((c for c in tree.walk_commands() if isinstance(c, __import__("discord").app_commands.Command)
                        and not getattr(c, "hidden", False)), key=lambda c: c.qualified_name)
        if slash:
            total += len(slash)
            body.extend(["## ⚡ Slash commands", "",
                         "_Slash commands have pick-lists/autocomplete for branch, rank and action options._\n",
                         "| Command | Description | Permission |", "|---|---|---|"])
            for c in slash:
                desc = (c.description or "").strip().split("\n")[0].replace("|", "\\|")
                body.append(f"| `{slash_signature(c)}` | {desc} | {slash_perms_of(c)} |")
            body.append("")
    head = ["# Command reference", "", f"{total} commands. Default prefix `,`. `<required>` `[optional]`.",
            "", "Generated from visible cog commands (prefix and slash). Aliases also use the prefix. The permission column is",
            "not a complete authorization policy: global checks, server authorization, private mode, role",
            "hierarchy and command-specific checks can also apply. Use `,help <command>` for contextual help.",
            "Hidden developer commands are intentionally omitted.", "", ""]
    return "\n".join(head + body).rstrip() + "\n"



def render_developers(bot) -> str:
    """A separate, explicit reference for privileged commands, generated from their actual signatures."""
    body = ["# Developer command reference", "",
            "These commands require developer/owner authorization and some have additional checks. They can",
            "affect the host, the bot or multiple servers. Restrict developer access, review commands before use,",
            "and never run destructive tests in production. See [developer operations](DEVELOPERS.md).", "",
            "The default prefix is `,`. `<required>` and `[optional]`; aliases also use the prefix.", ""]
    for cog in sorted((c for c in bot.cogs.values() if c.qualified_name in {"Owner", "Authorization", "DevTools"}),
                      key=lambda c: c.qualified_name):
        cmds = sorted(cog.walk_commands(), key=lambda c: c.qualified_name)
        if not cmds:
            continue
        body.extend([f"## {cog.qualified_name}", "", "| Command | Description |", "|---|---|"])
        for cmd in cmds:
            aliases = f" ({', '.join(cmd.aliases)})" if cmd.aliases else ""
            description = (cmd.help or cmd.short_doc or "").strip().split("\n")[0].replace("|", "\\|")
            body.append(f"| `,{signature(cmd)}`{aliases} | {description} |")
        body.append("")
    return "\n".join(body).rstrip() + "\n"


def badges(readme: str, commands: int, modules: int) -> str:
    """Update optional legacy count badges if a README uses them."""
    readme = re.sub(r"badge/commands-\d+", f"badge/commands-{commands}", readme)
    return re.sub(r"badge/modules-\d+", f"badge/modules-{modules}", readme)


def counts(text: str) -> tuple[int, int]:
    """(commands, modules) as written in the generated reference."""
    total = int(re.search(r"^(\d+) commands\.", text, re.M).group(1))
    return total, len(re.findall(r"^## ", text, re.M))


async def build() -> tuple[str, str]:
    tmp = tempfile.mkdtemp()
    os.environ.setdefault("DISCORD_TOKEN", "x")
    os.environ.setdefault("OWNER_IDS", "1")
    os.environ["DB_PATH"] = os.path.join(tmp, "docs.db")
    os.environ.pop("LAVALINK_URI", None)
    import logging
    logging.disable(logging.CRITICAL)
    from core.bot import Veil
    bot = Veil()
    await bot._async_setup_hook()
    await bot.setup_hook()
    try:
        return render(bot), render_developers(bot)
    finally:
        await bot.close()


def main() -> int:
    text, dev_text = asyncio.run(build())
    readme = README.read_text(encoding="utf-8")
    fresh = badges(readme, *counts(text))
    if "--check" in sys.argv:
        stale = [name for name, ok in (("docs/COMMANDS.md", OUT.read_text(encoding="utf-8") == text),
                                       ("docs/DEVELOPER_COMMANDS.md", DEV_OUT.read_text(encoding="utf-8") == dev_text),
                                       ("the README badges", readme == fresh)) if not ok]
        if stale:
            print(f"{' and '.join(stale)} out of date — run: python scripts/gen_commands.py")
            return 1
        print("Command references and README badges are up to date")
        return 0
    OUT.write_text(text, encoding="utf-8")
    DEV_OUT.write_text(dev_text, encoding="utf-8")
    README.write_text(fresh, encoding="utf-8")
    print("Wrote command references and README badges")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
