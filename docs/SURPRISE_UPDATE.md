# Security-first moderation and reliability update

## Audit scope and findings

This is a targeted audit of moderation confinement/release, recovery journals, role policy, selected HTTP
response handling and the existing test/CI baseline—not a complete review of every command or subsystem.
Historical reports describe their own baselines; current behavior was checked in source and tests.

1. **High: jail release authority.** `unjail` restored saved roles without the current role-assignment
   checks used by ordinary role commands. A saved role could have gained native or Veil privileges since
   the snapshot was recorded. It now checks target hierarchy and current grant policy for every eligible
   role, including Antinuke's dangerous-permission guard. A denied grant leaves the full record intact.
2. **High: lost jail/honeypot recovery.** Jail and honeypot quarantine previously saved roles after the
   Discord edit. A crash or timeout could leave stripped members without a snapshot. Both now save before
   editing. Repeated honeypot triggers cannot replace an existing snapshot. Manual and honeypot quarantine
   share an in-process per-guild lock.
3. **High: confinement-role privilege changes.** Jail and quarantine roles can acquire staff, Veil or
   security-bypass privileges after initial setup. Manual confinement, honeypot quarantine and rejoin
   reapplication now check current automatic-role safety, hierarchy and user-specific blacklist policy.
   Unsafe roles are not assigned; existing holders and configuration are not silently modified. Automated
   rejoin failures are logged and leave the record for review. This may stop an existing confinement role
   from being applied until an owner fixes its privileges. Review existing confinement roles before upgrading.
4. **Medium: silent skipped restores.** Jail release now retains skipped IDs for review and reports the
   count. Quarantine and jail preserve earlier review IDs if another release adds new ones. The new
   owner/developer-only `,recoveryreview` lists saved member and role IDs without pinging anyone; it is
   read-only and never grants or removes roles.
5. **Medium: unbounded image generation response.** Generated images now use the existing streaming 8 MiB
   response limit, including responses without a trustworthy Content-Length, instead of an unbounded read.
   Oversized responses report an error and the temporary status message is still cleaned up.

## Operator notes

- Back up before deploying; follow [HARDENING.md](HARDENING.md). Review current jail and quarantine roles:
  they must be below the bot, unmanaged, non-default, not blacklisted, and free of staff permissions,
  Veil permission levels, fake permissions and security bypasses. Also review member-specific blacklists.
- `,unjail` now needs current authority over the target and each restored role. A sensitive role may
  require the server owner or a developer. Denial leaves the original snapshot; after resolving the policy,
  retry. A successful release can omit ineligible roles: review IDs with `,recoveryreview` and handle any
  restoration manually under current policy. The report has no delete action and historical IDs can persist.
- The bot will no longer strip a member if a quarantine role cannot be found or created. A failed or
  timed-out jail/quarantine edit can still have succeeded remotely. The saved intent alone does not prove
  it did; inspect Discord before release or retry. An already-recorded honeypot quarantine does not rerun.
- Existing `jail`/`quarantine` JSON gains optional `recovery_review` entries. No schema migration is
  needed. Do not downgrade with unresolved recovery state without a backup and manual review: older code
  lacks these protections and may not report or preserve skipped IDs. Rollback can restore unsafe behavior.

## Remaining limitations

Discord and SQL are not one transaction. Locks are process-local; one bot process per guild remains the
supported operational approach. Other writers and direct database edits can race these workflows. A failed
post-edit SQL save can leave a snapshot whose roles have already been restored. Full member-role edits can
race independent role changes. Quarantine channel-overwrite setup remains best effort and does not prove
that a member is fully confined. Other restoration paths (developer strip, deleted-role recovery and
Antinuke rollback) and all bot subsystems have not been proven safe by this update. The new role-review
list is not a grant queue or a full historical audit. HTTP safety work is limited to the image-generation
response; other integrations still need independent size/timeout/redirect review. Do not treat tests as a
production security certification.

## Validation

The unmodified branch baseline on local Python 3.11 was 1,556 passed with optional PostgreSQL tests
running via `pgserver`. Focused regression tests cover saved-before-edit boundaries, failure retention,
current authorization, unsafe confinement roles, concurrent manual/honeypot actions, rejoin, review
output and oversized generated-image responses. Final local run: **1,566 passed**, including disposable PostgreSQL tests. Ruff, compilation,
`pip check`, generated-command checks and `git diff --check` passed; the only test warning was
Python 3.11’s `audioop` deprecation from discord.py. Live Discord, OAuth, Lavalink and production PostgreSQL were not exercised.
