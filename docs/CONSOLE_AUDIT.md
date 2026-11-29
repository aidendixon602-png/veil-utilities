# Console refresh and targeted repository audit

[README](../README.md) · [Hosting and console settings](HOSTING.md#console-output) · [Configuration](CONFIGURATION.md)

## Scope and limits

Reviewed from baseline `afbc08242bf8b49da38f9109e80d8b3756e9b970` (the Antinuke-test removal).
This is a **targeted offline review, not a security certification, exhaustive line-by-line audit or live deployment**.
The work covers console/startup diagnostics, logging destinations and redaction, reconnects, optional dashboard
startup/cleanup, dependency advisories, and selected high-risk permission, moderation, role, ticket and recovery paths.
Previously reported findings were checked against current code rather than assumed fixed because tests pass.

No live Discord login, destructive Discord action, Wispbyte access, ngrok connection or production database change
was performed. Existing runtime Antinuke protections and permission policy were not removed or redesigned. The
previously removed dedicated Antinuke tests were not restored. Audit probes used mocks and an in-memory SQLite
database, not a server-side simulation command.

## Implemented console and lifecycle fixes

- **One logging pipeline:** boot messages and application records use a UTC timestamp, actual log level and full
  logger name. Stdout is flushed for panel consoles; application records also go to a 5 MB rotating log with three
  backups. Before file configuration, bootstrap messages are stdout-only. A preconfigured root logger cannot hide
  application records. Application verbosity is validated through `LOG_LEVEL`.
- **Quiet idle behavior:** periodic status output is disabled by default. `CONSOLE_HEARTBEAT=true` opts into a
  five-minute structured `INFO` status line. Actual Discord network heartbeats, presence refreshes, background
  jobs and reconnect behavior remain enabled. Reconnect delays no longer print repeated countdown messages.
- **Readable startup:** streamable rows replace the clipped fixed-width card. Full account IDs are retained,
  shard information no longer pretends every process is shard zero, and NaN/infinite/missing latency is reported
  as unavailable. Guild member-count totals are labeled as reported members, not unique/cached users. Startup
  summary rows appear once per bot instance; later readiness/resume events use short lifecycle lines.
- **Truthful health labels:** a loaded Antinuke cog is not proof that protection is enabled in every server or has
  sufficient permissions. A local dashboard bind is not proof of a working public tunnel, and a connected tunnel
  is not proof of successful OAuth. Partial extension loads are warnings with the missing extension names.
- **Meaningful command levels:** successful commands use `INFO`, expected rejections use `WARNING`, and unexpected
  command exceptions use `ERROR`. Host summaries include the command name, numeric user/guild IDs, duration when
  available, and exception class—not command arguments or arbitrary exception messages. Existing Discord log-card
  and command-error handling are separate.
- **Safer handler output:** known environment/configured secrets, token/webhook patterns and URL credentials are
  scrubbed in both console and file output, including exception and stack text. Control characters are escaped;
  continuation lines are indented. Formatting does not leave a raw exception cache for the next Veil handler.
  Formatting/write failures use a generic stderr fallback instead of Python logging's raw message/argument dump.
  Redaction no longer initializes settings before `.env` is loaded. Logs remain private: unknown sensitive text,
  operational IDs, native SDK output and host messages are not guaranteed safe to share.
- **Optional dashboard cleanup:** a failed/cancelled backend bind cleans up its runner. A failed/cancelled tunnel
  setup attempts to stop the listener. A cleanup exception no longer aborts the bot or replaces the safe tunnel
  diagnosis; failed cleanup retains ownership for a shutdown retry. This does not fix an external ngrok outage.
- **Failure status:** unexpected fatal main-loop exceptions now log their traceback and exit nonzero, rather than
  returning a success exit code. Transient connection/rate-limit failures still follow the bounded retry path.
  A normally closed bot session is informational, not an invented outage, duplicate-instance or memory diagnosis.
- **Current deployment documentation:** active guides now match the actual `.env`-before-sync order and process
  environment precedence. The destructive default Git sync and explicit developer `,gitpull` reset are unchanged;
  disable automatic sync for controlled deployments. Dashboard sessions are process-local and do not survive a
  restart, even with a fixed signing secret. Historical audit snapshots describe earlier behavior.

### Example format

Illustrative output only, not a live connection test:

```text
2026-11-28 13:59:05Z | INFO     | veil | Bot Account: ExampleBot#0001 (ID: 123456789012345678)
2026-11-28 13:59:05Z | INFO     | veil | Gateway Latency: 154ms | 1 shard(s)
2026-11-28 13:59:05Z | INFO     | veil | Loaded Commands: 546 commands across 25 modules
2026-11-28 13:59:05Z | INFO     | veil | Security Status: Antinuke loaded; enablement and permissions are per server
2026-11-28 14:00:00Z | WARNING  | veil.logs | Command ,logs set | user=123 | guild=456 | status=failed | duration=6ms | cause=MissingPermissions
2026-11-28 14:10:00Z | WARNING  | veil.gateway | Shard 0 disconnected; automatic reconnect will be attempted
2026-11-28 14:10:02Z | INFO     | veil.gateway | Shard 0 session resumed
```

On Wispbyte, an idle console with no new lines is normal. Update the hosted files and perform a controlled restart
to load core/entry-point changes; reloading cogs alone is insufficient. Do not launch a second bot instance.

## Follow-up from hosted startup output

A subsequently supplied Wispbyte log reached Gateway ready, loaded all 25 extensions / 546 commands, and reported
an ngrok tunnel connection. This is evidence from the operator's sample, not a live check performed by this review;
it still does not verify OAuth login or prove all future tunnel sessions will connect.

The same sample exposed a **false `Database: not connected` summary** immediately after successful database setup.
The summary expected `is_connected`, but neither real database adapter implemented it. An offline reproduction
returned `1` from SQLite's `SELECT 1` while printing the disconnected row; the earlier console test double had
supplied the nonexistent attribute and masked the bug.

Both adapters now expose a read-only initialized/open lifecycle property, and publish their connection/pool only
after schema initialization succeeds. Failed or cancelled setup closes the unpublished handle. Successful close
clears the state. Regression checks use real SQLite and disposable PostgreSQL connections through startup, close
and reconnect, plus injected initialization failures/cancellation. This status does not poll SQL or certify
current network/disk health; use the bounded `,ping` probe for an actual round trip.

Routine `Requirement already satisfied`, package-index, marker-skip and pip-upgrade lines come from the panel's
installation command **before** Veil starts. The [hosting example](HOSTING.md#panel-hosts-including-wispbyte) uses
one `--quiet` and `--disable-pip-version-check`, retaining warnings/errors and the failure exit code. Python 3.12
skipping the Python-3.13+ `audioop-lts` requirement is expected. A hosting panel's timestamp and Veil's UTC timestamp
are independent; application log settings cannot remove the panel's own prefix.

The supplied `1/3` Lavalink result means one node reported online at that sample, not a bot-startup failure or proof
that playback has been tested. The broader findings below remain open; this follow-up changes diagnostics and
initialization cleanup, not permission caching, protection policy or restoration behavior.

## Broader findings still open

**These are existing issues, independently reproduced offline during this review. They are not fixed by the console
refresh.** Priorities below are review judgments, not CVSS scores. Mock success demonstrates a reachable code path
under the stated conditions, not that a production server has been exploited. Address these in separate, focused
changes with authorization/failure-mode coverage and disposable-server validation where necessary.

| Priority | Finding and evidence | Code / recommended next action |
| --- | --- | --- |
| High | **Discovered developer identities can be too broad and stale.** Startup accepts application team IDs without checking accepted membership and accumulates IDs. A mocked invited member gained operator access and remained an operator after a later discovery omitted them. | [`Veil.discover_developers`](../core/bot.py), [`is_app_operator`](../core/perms.py). Filter accepted membership, replace discovered identities on refresh, distinguish configured owners from discovered IDs and design revocation/failure behavior. The dashboard's fresh accepted-member check is a different path. |
| High | **Private-message embed export lacks source-channel authorization.** A caller with Manage Messages in the invoking channel passed the command check and exported an embed from an unreadable source channel known by link; no source permission check ran. The bot itself must be able to fetch the message. | [`Config._resolve_message`](../cogs/config.py), [`Utility.embedcode`](../cogs/utility.py). Check source guild/channel visibility and message-history access before fetching/returning content, including reply/reference paths. |
| High | **Containment can stop before punishment and alerts on a permission-revocation database failure.** A simulated write failure in `_revoke_bot_perms` escaped `respond`; neither `_punish` nor `_send_alert` was attempted. | [`Antinuke.respond` / `_revoke_bot_perms`](../cogs/antinuke.py). Isolate independent containment steps, record failures and still attempt punishment/alerts. Do not treat a database failure as proof that containment succeeded. |
| High | **Failed permission writes can remain effective in memory.** SQLite and PostgreSQL `set_config` publish before persistence and return mutable cached documents. A failed fake-permission grant left no database row but retained the ban permission in the live cache. The newer committed-write helper does not protect callers that already mutated a shared document. | [`Database` / `PostgresDatabase`](../core/db.py), [`Settings.grant`](../cogs/settings.py). Use detached documents, persist first, then publish; audit legacy mutation sites and uncertain commit outcomes. |
| High | **Restored channels can lose deny overwrites for uncached members.** Rebuilding two overwrites (everyone allow + uncached member deny) produced only the allow. Missing deny targets can broaden access. | [`_overwrite_map` / `restore_channels`](../core/nukerestore.py). Resolve or explicitly flag missing targets; do not report a privacy-sensitive restoration as complete with silently omitted denies. |
| Medium | **A user-role blacklist lookup fails open.** When only `userrolebl` returned invalid JSON and the other role policies were valid, a complete self-role button callback still granted the role. Other role-safety policies do fail closed; this gap is specific to this lookup. | [`get_user_role_blacklist_config`](../core/utils.py), [`RoleButton.callback`](../cogs/config.py). Distinguish an empty policy from an unavailable/malformed policy and stop grants on the latter. Safe role removal should remain possible. |
| Medium | **Automod's spam counter discards its first sample.** Ten rapid messages with a two-message/ten-second configuration caused zero detections and retained zero counters because a one-item queue is immediately removed. | [`Automod.check`](../cogs/automod.py). Retain active counters, prune genuinely expired/idle entries, and verify thresholds with a deterministic clock. |
| Medium | **Ticket closure can delete the only transcript source after every upload fails.** Both log-channel and opener-DM sends raised Forbidden in the probe; tracking and the channel were still deleted. The later deletion-failure message can also claim the transcript was saved without confirmation. | [`Tickets._close_ticket`](../cogs/tickets.py). Require confirmed durable transcript storage or an explicit acknowledged discard path before destructive closure; handle size and delivery failures. |
| Medium | **Claiming a VoiceMaster channel leaves the previous owner's native powers.** The claim granted the new owner Manage Channels/Move Members while the old owner retained them. Transfer commands clear the old overwrite, but the claim path does not. | [`VoiceMaster.set_owner`, `vc_claim` and interface claim](../cogs/voicemaster.py). Revoke only the previous ownership-specific permissions, preserve unrelated overwrites and handle partial Discord/SQL failures. |
| Medium | **Raid recovery loses original permission state and retry information.** An explicit send-messages allow became False then None, not its original True. A failed unlock left the channel locked but discarded `raid_state`; a later end attempt had nothing to retry. | [`_lock_channels`, `_unlock_channels`, `end_raid`](../cogs/antinuke.py). Save exact original overwrites and retain per-action recovery state until success or explicit operator acknowledgment. |

### Operational observations from the supplied log

- `Server marked as running` is a hosting-container state, not proof of Discord readiness.
- The repeated five-minute lines were application status output, not Discord's protocol heartbeats. Suppressing
  them does not change Gateway health. The supplied 140–189 ms samples alone do not establish a connectivity bug.
- `Dashboard tunnel could not start (session connection: no ngrok error code returned)` establishes an ngrok SDK
  connection failure. It does not identify a bad authtoken, network rule, account setting or quota as the cause.
  Check ngrok/account/outbound connectivity on **Wispbyte**, not localhost on the operator's PC. Keep the dashboard
  disabled if it is not needed; never expose its unencrypted backend or disable TLS verification as a workaround.
- `1/3 Lavalink nodes online` means a degraded optional music pool, not that the Discord bot failed to start.
- `,logs backfill` durations include interactive confirmation/collection time; these samples do not prove the
  asyncio event loop was blocked. Existing history imports remain bounded and do not perform bans/unbans.
- `AUTO_SYNC_GIT=0` is appropriate for a controlled deployment. Updating files does not itself prove that the bot
  process has loaded every change; use the normal update/restart flow and verify the new startup format.

## Verification

- Baseline: **1,456 tests passed** on Python 3.11, including disposable PostgreSQL coverage; command references,
  Ruff, smoke test and `pip check` passed.
- Added focused checks for UTC/levels, untruncated IDs, finite latency, default silence/optional status, continued
  presence updates, shard transitions, one-time ready summaries, non-TTY UTF-8 stdout, application log thresholds,
  both-output exception/stack redaction, control-character escaping, configuration boot ordering, meaningful
  command failure levels, backend bind cleanup and cancelled/failed tunnel cleanup.
- The broader audit's ten finding categories above were reproduced with offline mocks / in-memory SQLite.
- `pip-audit` against PyPI: **31 resolved runtime packages, zero known advisories** at this check. Dependencies are
  lower-bound ranges, not a lockfile; this does not certify code safety or future resolutions.
- Bandit candidates were manually triaged. Fun-command MD5 use is nonsecurity, developer-gated `exec`/shell are
  intentional privileged features, and reviewed SQL-format candidates are internal construction or HTML, not
  evidence of a confirmed SQL injection. The developer-discovery issue still makes operator boundaries important.
- Initial console-refresh local validation: **1,501 tests passed** on Python 3.11 (including disposable PostgreSQL), one upstream
  `audioop` deprecation warning; Ruff, generated command references, syntax compilation, `pip check` and the smoke
  test passed (**25 modules / 546 commands / no clashes**). Handler-format/write-failure privacy checks are included.
- Database-status follow-up local validation: **1,521 tests passed** on Python 3.11, including real SQLite and
  disposable PostgreSQL lifecycle checks and 20 additional failure/lifecycle cases. Ruff, generated command
  references, syntax compilation, `pip check`, smoke (**25 modules / 546 commands / no clashes**) and whitespace
  checks passed. Thread-exception warnings were treated as errors; only the upstream `audioop` warning remained.
  This narrow follow-up did not rerun the initial broader probes or Bandit scan, and adds no dependency changes.
- GitHub CI results are recorded in the associated pull requests. Passing offline tests are not a substitute for
  actual hosting connectivity, Discord permissions, interaction timing or production failure tests.
