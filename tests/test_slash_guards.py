"""Slash commands honour the same server guards as prefix commands: disabled and killswitched commands (by full name
or by group), and per-server command role restrictions on the command or its group."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cogs.staff import BranchGroup, Staff

GUILD = 5
OWNER = 1
MEMBER = 50
MANAGER_ROLE = 900
OTHER_ROLE = 901


def _command(name: str):
    group = BranchGroup()
    return next(c for c in group.commands if c.name == name)


def _cog(settings: dict, restrictions: dict | None = None, *, killswitch=()):
    async def get_config(guild_id, module, default=None):
        if module == "command_restrictions":
            return restrictions if restrictions is not None else {}
        return settings
    bot = SimpleNamespace(maintenance=None, private_mode=False, killswitch=set(killswitch),
                          db=SimpleNamespace(get_config=AsyncMock(side_effect=get_config)),
                          is_authorized=lambda gid: True, is_staff_member=AsyncMock(return_value=True),
                          is_trusted=AsyncMock(return_value=True))
    cog = Staff.__new__(Staff)
    cog.bot = bot
    return cog


def _interaction(command, *, user_id=MEMBER, role_ids=()):
    async def send_message(*args, **kwargs):
        return None
    return SimpleNamespace(
        guild=SimpleNamespace(id=GUILD, owner_id=OWNER, get_channel=lambda c: None),
        guild_id=GUILD, channel_id=9, command=command,
        user=SimpleNamespace(id=user_id, roles=[SimpleNamespace(id=r) for r in role_ids]),
        response=SimpleNamespace(send_message=AsyncMock(side_effect=send_message), defer=AsyncMock(),
                                 is_done=lambda: False))


def _reply(it) -> str:
    kwargs = it.response.send_message.await_args.kwargs
    return kwargs["embed"].description if "embed" in kwargs else kwargs.get("content", "")


def _check(cog, it) -> bool:
    import core.perms as perms
    original = perms.is_bot_developer
    perms.is_bot_developer = lambda user, bot: False
    try:
        return asyncio.run(cog.interaction_check(it))
    finally:
        perms.is_bot_developer = original


def test_disabling_a_group_blocks_its_subcommands_as_prefix_commands_are():
    cog = _cog({"disabled": ["branch"]})
    it = _interaction(_command("create"))
    assert _check(cog, it) is False
    assert "temporarily disabled" in _reply(it)
    # an unrelated group is unaffected
    assert _check(_cog({"disabled": ["branch"]}), _interaction(_command("create"))) is False


def test_disabling_the_full_name_blocks_only_that_subcommand():
    cog = _cog({"disabled": ["branch delete"]})
    assert _check(cog, _interaction(_command("delete"))) is False
    assert _check(_cog({"disabled": ["branch delete"]}), _interaction(_command("create"))) is True


def test_killswitch_by_group_name_blocks_subcommands():
    cog = _cog({}, killswitch=("branch",))
    assert _check(cog, _interaction(_command("list"))) is False


def test_role_restriction_on_a_command_only_lets_listed_roles_run_it():
    restrictions = {"branch create": [str(MANAGER_ROLE)]}
    cog = _cog({}, restrictions)
    assert _check(cog, _interaction(_command("create"), role_ids=())) is False
    assert _check(cog, _interaction(_command("create"), role_ids=(MANAGER_ROLE,))) is True
    assert _check(cog, _interaction(_command("list"), role_ids=())) is True  # no restriction on it


def test_role_restriction_on_the_group_applies_to_its_subcommands():
    cog = _cog({}, {"branch": [str(MANAGER_ROLE)]})
    assert _check(cog, _interaction(_command("list"), role_ids=(OTHER_ROLE,))) is False
    assert _check(_cog({}, {"branch": [str(MANAGER_ROLE)]}), _interaction(_command("list"), role_ids=(MANAGER_ROLE,))) is True


def test_the_server_owner_bypasses_role_restrictions_and_stale_restrictions_fail_closed():
    cog = _cog({}, {"branch create": [str(MANAGER_ROLE)]})
    assert _check(cog, _interaction(_command("create"), user_id=OWNER, role_ids=())) is True
    broken = _cog({}, {"branch create": "not-a-list"})
    assert _check(broken, _interaction(_command("create"), role_ids=(MANAGER_ROLE,))) is False


def test_command_names_cover_the_full_name_and_every_group_above_it():
    from cogs.staff import _command_names
    qualified, names = _command_names(_command("create"))
    assert qualified == "branch create" and names == {"branch create", "branch"}
    assert _command_names(None) == ("", set())
