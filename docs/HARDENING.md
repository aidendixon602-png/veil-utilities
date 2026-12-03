# Operations, configuration and recovery hardening

## What changed

- Readiness logs include the **loaded commit**, not just the version string. Developer `,system` / `,health`
  also reports it, separate dashboard observations and local Lavalink node counts. Database health there
  uses the existing bounded SQL probe. Startup database status remains connection lifecycle, not a probe.
  A tunnel connection is not evidence of a successful OAuth login; music connectivity does not prove playback.
- Command summaries log only allowlisted denial codes for instrumented role checks: actor/bot role
  hierarchy, target hierarchy, managed/default role, ordinary blacklist and hard blacklist. Arbitrary
  exception messages, command arguments and caller-provided codes are not added to host summaries.
  Other errors may still show only their exception class. Existing developer error tools remain available.
- Both SQL adapters return detached configuration snapshots. Mutating a read no longer changes live cache
  policy without a successful write. Both single and batch config writes publish detached values only
  after persistence. SQLite serializes access on its shared connection and rolls failed/cancelled writes
  back rather than allowing a later writer to commit them accidentally.
- `update_config(guild_id, module, mutate)` reads SQL and uses compare-and-swap, retrying conflicts.
  It is tested across independent SQLite and PostgreSQL connections. Mutators are synchronous and must
  have **no external side effects**, because they may run repeatedly. Panic/raid journal writes use this
  API to avoid overwriting unrelated settings changed by another participating writer.
- Panic/raid operations save intent **before** each role/channel/restriction edit. Failed/unconfirmed
  operations keep recovery records. Successful recovery removes each item only after Discord accepts it.
  New journals preserve explicit `send_messages=True` separately from inherited `None`, original role
  permission bitfields, and prior invite/DM pause deadlines. Unrelated overwrite flags are retained.
  Independent role permission/restriction changes stop automatic restoration for those records rather
  than overwriting operator changes. Already-locked channels are not claimed by the operation.
- Panic and raid transitions are serialized per guild within one cog/process and cannot overlap each
  other. An incomplete recovery remains active; review Discord, then retry `,an unpanic` or `,antiraid end`.
  New mode starts will not discard those records. Deleted channels/roles keep unresolved records for review.
- Quarantine writes its saved role IDs before editing the member. A failed release does not pop the
  original cached recovery record. Release checks current actor/target hierarchy and role-grant policy,
  including sensitive Veil/trust-bearing roles. It does not turn saved IDs into authority to grant roles.
  Blacklisted/missing/unmanageable saved roles are skipped and retained in `quarantine.recovery_review`;
  the reply reports the skipped count. A grant-policy denial leaves quarantine intact.
- Single-member and guild blacklist scan actions refetch membership, intersect current roles with the
  original preview, and recheck authorization, target protection, policy and bot hierarchy. They don't
  silently extend a preview to newly acquired roles. Lookup failures skip the action. Uncertain removals
  are reported as unconfirmed, not retried automatically. Authorize All remains a broad trust operation;
  use individual role exceptions instead when possible.

## Backup and deployment

1. Use a maintenance window. Review any active quarantine/panic/raid state and existing recovery records.
2. Back up privately. For SQLite, from the repository root:

   ```sh
   python scripts/backup_database.py /actual/path/veil.db backups/pre-hardening.db
   python scripts/backup_database.py backups/pre-hardening.db backups/restore-check.db
   ```

   The utility uses SQLite's online backup API (including committed WAL data), verifies `quick_check`,
   creates an owner-only file and refuses to overwrite a destination. A regression test restores a live
   WAL snapshot and checks the restored data/integrity. It does not back up `.env`, attachments or external
   services. Keep separate encrypted, access-controlled backups outside the repository/host.
3. For PostgreSQL, use the hosting provider's snapshot/restore workflow or `pg_dump`/`pg_restore` against
   a disposable database first. Keep credentials out of shell history and logs. The SQLite utility does
   **not** back up PostgreSQL. A production PostgreSQL backup/restore has not been exercised here.
4. Deploy the reviewed files with `AUTO_SYNC_GIT=0`, then restart. Existing `,gitpull` already plans hot
   reload versus restart, and `,version` already compares loaded/on-disk/remote revisions. Verify those
   and the new loaded-commit readiness row; a process restart alone does not download files.
5. Smoke-test in a disposable Discord guild: Administrator hierarchy denials, a filtered quarantine
   release, panic/raid recovery with an explicit channel allow, and a deliberate permission failure.
   Confirm that incomplete recovery stays visible and can be retried after fixing permissions.
6. Restore drills must use a **new** database path/database first. To restore production SQLite, stop all
   bot processes, preserve the current database plus WAL/SHM files as a separate incident backup, create
   a verified restored database at a new path, point `DB_PATH` there and restart. Do not overwrite a live
   SQLite database or pair a restored file with old WAL/SHM sidecars.

## Rollback and limitations

- No schema migration is required: journals add fields to existing JSON documents. Back up before rollout.
  **Do not downgrade with active recovery records**: older code ignores preserved prior values and can
  discard failed recovery state. Complete/review recovery first or restore the matching pre-upgrade database
  and code in a maintenance window, accepting that restoring an old backup loses subsequent database writes.
- Legacy journals have no exact original channel allows/restriction deadlines. They retain the legacy
  best-effort fallback; this update cannot reconstruct settings never recorded. Review them manually.
- SQL and Discord cannot commit atomically. A process can die after Discord succeeds and before recording
  completion; recovery is designed to retain intent, not guarantee exactly-once edits. HTTP timeouts may
  be ambiguous. Gateway/audit/member caches and operator edits can still race checks and requests.
- Configuration snapshots prevent accidental shared-cache mutation, not all lost updates. Legacy
  whole-document read/modify/set writers, dashboard revisions, other processes and direct SQL can still
  overwrite newer data. Cache entries are not distributed-invalidated. Migrating **every** writer to
  atomic field-level operations remains work; this change does not claim a global database transaction.
- Run one bot process per deployment. Recovery locks are process-local, not distributed leases. Do not
  start two processes against the same guild to test failover. Cross-process SQL CAS tests do not establish
  safe concurrent Discord recovery or multi-process policy coherence.
- Quarantine and other older full-role-list edits can race independent role edits. Developer strip/jail,
  rejoin, automatic rewards and deleted-role restoration are separate workflows; this is not a proof that
  every regrant path is safe. Deleted-message recovery and restoration of original Discord IDs are impossible.
- Recovery-review IDs are retained for operator inspection; they are not automatically retried grants.
  No new dashboard control to edit/discard conflicted recovery records is provided. Back up and have a
  qualified operator inspect unresolved records rather than deleting them to force a new panic/raid.

## Validation

The unmodified branch baseline passed 1,513 tests, with one optional PostgreSQL skip before installing
`pgserver`. Current CI already runs Python 3.10–3.13 tests, Ruff, generated command documentation checks,
a disposable PostgreSQL job and dependency auditing. This update adds regression coverage to those existing
jobs rather than bypassing failures or adding a second, redundant test pipeline.

Local validation uses Python 3.11 and a disposable PostgreSQL server. It does not verify production Discord,
ngrok/OAuth, real Lavalink playback, production PostgreSQL, host filesystem durability or other Python runtimes.
Historical audit files describe their original baselines; use this document for the changes in this pass.

Final local validation: **1,556 passed**, including disposable PostgreSQL tests; no skips. Ruff,
Python compilation, generated command-reference checks and `git diff --check` passed. The remaining
warning is discord.py importing the deprecated Python 3.11 `audioop` module. No live bot was started.
