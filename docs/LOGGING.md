# Server logging

Veil routes server events to configured channel IDs or matching Veil log channels (`#join-logs`, `#command-logs`, `#message-logs`, `#member-logs`, `#role-logs`, `#channel-logs`, `#voice-logs`, `#veil-utilities-logging` / `#server-logs`, `#antinuke-logs`, `#mod-logs`, `#mute-logs`), while automatically skipping Ghost Vanguard channels (`#bans` and channels under `Ghost Vanguard Logs`) unless an owner or bot developer explicitly overrides and approves them.

Staff access changes (`/access` grants and revokes) are their own **Staff access** kind. Assign it a channel in `,logs` like any other kind; until then, or when it is off, they use the server log (`#veil-utilities-logging` / `#server-logs`), and nothing is created for it automatically.

`,logs` opens the interactive logging panel (restricted to the server owner and bot developers) where you can pick a category, assign a channel, create missing channels, switch a category to `off` or `auto`, or toggle role-blacklist reply DMs. `,logs list` shows a text summary, `,logs test` sends test cards, `,logs set <category> #channel` sets a destination directly, `,logs off <category>` disables a route, and `,logs auto <category>` resets a category to automatic/shared routing. Check channel visibility and bot View Channel, Send Messages and Embed Links permissions. Bulk transcripts additionally need Attach Files.

## Moderation history and other bots

New bans/unbans, including actions performed by another bot, use the **Moderation** (`bans`) route. To select
an existing destination and explicitly import recent history, run these **in that server**, as its owner or a
bot developer:

```text
,logs set bans #mod-logs
,logs backfill 100
```

`backfill` (alias `importbans`) previews the destination, count and time range, then asks the invoking user to
confirm. The default is the newest **100 combined ban/unban audit entries**; choose 1–500. It performs two
bounded, action-filtered audit scans, merges the results and posts oldest first. Discord normally retains audit
entries for 45 days; this is not a complete historical ban list. The bot needs **View Audit Log**, plus **View
Channel**, **Send Messages** and **Embed Links** in the destination. Reads are time-bounded; large imports can
take minutes to send due to Discord rate limits. The command does not change the route, create channels or run
on startup.

History cards preserve the **actual audit executor** (including another bot), the original audit reason,
original event timestamp, target ID and audit-entry ID. They are labeled **Imported audit history**, not a
claim that the target is currently banned. Unknown/deleted users are represented by their IDs. A reason such
as `Genreban - authorised by name (user ID)` remains reason text; it is not treated as verified attribution to
that human. Known runtime secrets are scrubbed, but arbitrary sensitive text in reasons may remain: review
who can read the destination. No mentions are pinged.

**Imports never ban or unban anyone and have no action buttons.** New live cards retain the existing
permission-checked Unban/Reban buttons. Ignored target users are skipped. The owner/developer check, route,
View Audit Log and destination permissions are rechecked after confirmation and during the import; changing
them stops the import rather than redirecting its remaining messages elsewhere. Discord sends are separate
requests and can race permission or configuration changes.

A persistent `moderation_log_deliveries` journal stores only guild/channel/audit/message IDs and a delivery
state. New audit-resolved live cards and imports share it, so repeating an import or overlapping it with a live
event normally does not post that audit ID twice to the same destination, including after a restart. A new
destination has a separate journal. **Legacy cards and live events without an unambiguous audit ID cannot be
reliably deduplicated and may overlap with imported history.** Existing channel messages are not scanned or
rewritten. No Discord message send and SQL write can be made atomic; this is not an exactly-once guarantee.

A timeout, disconnect, cancelled task or unconfirmed post-send database write can leave a **pending** row.
Such entries are not automatically reposted because the original send may have succeeded. An import stops
on a new send/journal failure and reports partial progress. Have a bot operator inspect the destination and
reconcile only the affected audit ID before retrying; never clear the journal wholesale. A definite HTTP
rejection (for example, missing send permission) releases its claim so an explicit retry is possible. Keep the
database persistent and backed up; losing it also loses duplicate tracking. Restart after deploying this
feature so the new journal table is created for SQLite or PostgreSQL.

## Setup and cleanup

Log channels are **never created automatically** when Veil joins a server or on startup; each server's owner (or a bot developer) must run `,logs setup` (or `,setuplogs`, or use the logging panel's create button). `,logs setup` creates a private `VEIL LOGS` category and any missing default channels (`join-logs`, `command-logs`, `veil-utilities-logging`, `antinuke-logs`, `role-logs`, `channel-logs`, `voice-logs`, and `mod-logs`), reusing existing Veil log channels and leaving disabled (`off`) routes untouched. `,logs cleanup` lists duplicate or leftover catch-all log channels without deleting anything; `,logs cleanup delete` removes only unused leftover catch-all channels and never touches active routes or Ghost Vanguard channels.

## Routes and exclusions

Explicit approved IDs take precedence. A positive but unreviewed, deleted or otherwise unresolved ID stops that category rather than falling through. `off` stops that category. When unset, joins/leaves may share the approved members destination, members the approved joins/leaves destination; messages, roles, channels and voice may share the approved server destination; timeouts may share approved moderation. Commands, moderation, server and antinuke have no shared fallback. An approved destination can be selected regardless of its name or category. Moving a destination or changing permissions later may affect delivery; review them periodically.

The exclusion lists are applied where listeners pass a source user/channel. Messages, voice and commands supply both where available; member, ban, timeout and member-role events use the subject user. Server-wide role/channel/invite/emoji events have no subject-user exclusion guarantee. Antinuke and the separate case/modlog streams have their own routing and may bypass server-log exclusions. Bulk message transcripts exclude ignored users, bots and Veil-cleaned messages. Logs contain message text and attachments, user IDs and moderation details. Restrict readers, consider consent and retention, and avoid logging channels with sensitive material. Scrubbing removes known secrets but is not comprehensive; no redaction guarantees arbitrary private information is removed.

Events depend on Discord intents and permissions, cache state and API delivery. Message edits/deletions and bulk events use cached messages; message-content and member intents may be restricted. Audit attribution is a best-effort correlation, not proof; message deletion cards do not name an actor because audit records can be aggregated. Delayed audit entries, simultaneous actions, restarts and unavailable audit permissions can omit or misattribute details. Delivery is not guaranteed: failed sends are warned locally, but events can be lost and are not automatically retried. Moderation's audit-ID journal tracks delivery claims, not a durable queue of message payloads. Notifications can be duplicated by other systems. Normal log sends suppress mentions. Test safely in a disposable server, not production.

Separate developer error/auth channels are managed by `core/devchannels.py`, not this server logging configuration. Automatic startup provisioning is disabled; existing stored IDs and `AUTH_LOG_CHANNEL` / `ERROR_LOG_CHANNEL` overrides remain usable. The internal provisioning helper still performs name-based category reuse and movement of stored channels and must not be used until separately reviewed. Antinuke's explicit alert channel and the case modlog are likewise separate destinations. This change does not modify external integrations or protection exemptions.
