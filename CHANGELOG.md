# Changelog

## Roblox verification reads profile text through Open Cloud

- `.roblox verify` failed for everyone because Roblox's public user endpoint no longer returns a profile description. It now reads the profile text from Open Cloud, using `ROBLOX_OPEN_CLOUD_API_KEY`, and never from a cache.
- Verification needs `ROBLOX_OPEN_CLOUD_API_KEY` set on the host. Without it, the reply says so.
- Rate limits, refused keys, missing users and network errors each get their own message instead of "couldn't find the code".

## Roblox link code sent privately

- `.roblox link` sends the verification code by DM instead of posting it in the channel. If DMs are closed, the reply asks the member to open them and run the command again.

## Privacy policy and data deletion

- Added [docs/PRIVACY.md](docs/PRIVACY.md): what the bot stores, what leaves it (and to which service), how long it's kept, and how to delete it.
- `.privacy` links the policy; `.privacy status` shows what the bot holds about you; `.privacy delete` erases your personal data across servers after a confirmation button. Safety records (bans, the blacklist, rank locks, security incidents, staff audit and suspension records, role-change journals) are kept on purpose and the command says so.
- Erasing also clears your in-memory AI chat history and snipe cache.
- Developers should link the policy in the Discord Developer Portal (Privacy Policy URL) once the repository is reachable at that address.

## Command prefix is `.`

- The default command prefix is now `.` (was `,`). Set `PREFIX` in `.env` to keep a different prefix; server and personal prefixes still override it. Existing `PREFIX=,` installs keep working until they change it.
- Help, the generated command reference, the README and the operator guides use `.` examples. Command names and behaviour are unchanged.

## Antinuke status access

- Head Admin and higher Veil levels can view `,an` and `,an status`. The panel and settings remain restricted to the server owner and bot developers.

## Administrator role assignment

- Discord administrators can assign eligible roles below their own and the bot’s top roles without a Veil rank. Administrator alone no longer bypasses role blacklists; existing explicit blacklist bypasses still apply.

## Security-first moderation update

- Jail and honeypot quarantine save role recovery intent before Discord changes; honeypot and manual quarantine serialize within the process.
- Jail release rechecks current target and role-grant authority and keeps skipped role IDs for review. The new owner/developer `,recoveryreview` lists skipped jail/quarantine IDs without granting roles.
- Jail/quarantine roles are checked for current automatic-role safety and member-specific blacklists before confinement or rejoin grants. Unsafe existing roles must be fixed by an operator.
- Generated image downloads are capped at 8 MiB. See `docs/SURPRISE_UPDATE.md` for upgrade guidance and remaining limits.

## Operations and recovery hardening

- Added allowlisted command-denial diagnostics, loaded revision at readiness, and separate dashboard/music health observations.
- Configuration reads are detached snapshots; writes publish only after persistence. SQLite statements/batches roll back on failure and serialize on the shared connection. An optimistic SQL config update API is used by panic/raid journals. Legacy whole-document writers can still race.
- Panic/raid transitions journal intent before Discord edits, retain failed recovery records, preserve prior channel allows and invite/DM pauses, and refuse overlapping modes.
- Quarantine snapshots are saved before stripping; release checks current grant policy and keeps records on failure. Blacklist scan actions refetch membership and revalidate authority/policy.
- Added verified SQLite backup/restore tooling and concurrency, restart, failure, authorization and backup regression tests. See docs/HARDENING.md for rollout and remaining limitations.

## Role grant fix

- Actual Discord Administrators can assign ordinary blacklisted roles through individual role commands, with a member/role-only exception and no Antinuke trust. Caller and bot hierarchy remain enforced.
- Server owners and bot developers bypass caller role-position checks even when they also have Discord Administrator. Hard-blacklist restrictions remain unchanged.

- Message deletion, edit and bulk-deletion logs now use compact titled cards with content, context and IDs; edit logs retain more text in the log channel. Veil avoids recognized Vanguard destinations in setup and cleanup, and adds a read-only `,logs coexist` checklist and owner-controlled `,gvbridge` switch. Existing settings remain unchanged; Ghost Vanguard overlap must be disabled in Ghost Vanguard itself.

- Owners can give ordinary blacklisted roles through Veil without granting recipients broad role-blacklist authorization or Antinuke trust. Direct Discord owner grants use best-effort audit attribution and require View Audit Log; unverified grants can still be stripped. Scoped exceptions can be listed or revoked.

- Ordinary bot permission checks now accept effective Discord channel permissions and role-based fake grants alongside Veil levels. Independent Antinuke, developer and owner protections, assignment rank gates, helper limits and hierarchy remain in force. Private/staff-only mode now recognizes Discord staff permissions and appointed Antinuke admins. Review existing role and channel permissions before deployment. Fake-permission lists can be filtered by role, common Discord aliases are accepted, and bulk reset requires confirmation.

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **🟥 Expanded Roblox integration.** The single `,roblox <username>` lookup became a dedicated read-only cog with 19 commands: profiles by name/ID/link, user search, full avatars, username history, friends, groups with ranks, creations, badges, group overviews and role lists, per-member group rank, game and catalog-item cards, plus opt-in account linking (`,roblox link` → code in your own profile description → `,roblox verify`, `,roblox unlink`, `,roblox whois`). `,roblox setgroup` (Manage Server) sets a default group, falling back to the dashboard's saved group ID. All requests go through the new `core/roblox.py` client: fixed `*.roblox.com` hosts, validated IDs/usernames, no redirects, no credentials, 512 KiB response cap, 60-second bounded cache, paced concurrency and a 30-second cooldown on a 429. Links live in the new `roblox_links` table; a pending code expires after 15 minutes and is cleared on verification. Veil never asks for a Roblox password, cookie or API key, never writes to Roblox, and does not grant Discord roles from group rank. See [Roblox](docs/ROBLOX.md).

- **Current console and targeted audit report.** [Console audit](docs/CONSOLE_AUDIT.md) records the review scope, offline evidence, hosting observations and ten existing security/reliability findings that remain unresolved. Passing tests or a clean dependency-advisory scan is not a production security certification.
- **Explicit moderation audit-history import.** Server owners and bot developers can run `,logs backfill [limit=100]` (alias `importbans`) to preview and confirm importing the newest 1–500 combined ban/unban audit entries into the existing moderation route, including actions by other bots. Labeled history cards preserve the actual executor, full audit reason, original timestamp and audit ID without performing moderation or adding stale action buttons. New audit-resolved live logs keep their permission-checked buttons and share a persistent, destination-scoped delivery journal with imports. Repeated imports skip recorded IDs; uncertain sends stop for manual review rather than being blindly retried. Existing legacy/unresolved cards can overlap. See [server logging](docs/LOGGING.md#moderation-history-and-other-bots) for permissions, retention and delivery limits.
- **Developer help copy and Secret split.** `,help developer` now renders the Developer sections (Developer, Authorized servers, Channels, Genreban, Hard blacklist, Role permissions, Autorole, User blacklist, Role blacklist bypass, Ignore, DM) mapped to real Veil commands, and `,help secret` holds the sensitive tools (code execution, host & data, global blacklist, dangerous role tools, network & private). Added `,reloadall` and `,authedservers` aliases so the copied names work. README refreshed with a modern header, table of contents, full Developer/Secret command lists, and an updated project layout.
- **👻 on one hardcoded account's messages.** Every message weba_wa2 (`1277709272041394187`) posts in a server gets a 👻 reaction from Veil. It is built into the source (not a setting), sends no message, and needs **Add Reactions** in the channel; a miss is logged and ignored. See [built-in exemptions](docs/PERMISSIONS.md#built-in-exemptions).
- **Opt-in rejoin role restore.** Enable `,rejoinroles` to save a departing member's role IDs for 30 days. Staff can restore a returning member's roles with `,rejoinroles @member`; every role still passes the normal hierarchy, blacklist, Antinuke, and permissions checks. Disabling the feature erases saved snapshots.

### Changed

- **Compact Antinuke Status card.** `,an`, `,an status`, `,an config` and `,an settings` now use a simple enabled/disabled line, flat Rules list, real whitelist mentions and prefix-aware command hints, without branding, grouped profile summaries or buttons. Current settings are preserved, long whitelists are bounded at whole mentions, and enabled additional rules stay visible. The existing interactive controls, presets and Advanced editor remain at `,an panel`; owner/developer checks and enforcement are unchanged.
- **Stream-friendly bot console.** Startup, application and file logs now use UTC timestamps, real levels and component names. The clipped startup card is replaced by complete one-time rows and actual shard lifecycle messages; unknown latency is not shown as zero and loaded protection is no longer called universally active. Repetitive status output is off by default (`CONSOLE_HEARTBEAT=false`); opt-in status lines do not affect Discord's real heartbeat or presence refreshes. Added validated `LOG_LEVEL` and automatic `LOG_COLOR`, plain non-TTY output, meaningful command failure levels without arguments, and no reconnect-countdown spam. See [console settings](docs/HOSTING.md#console-output).
- **Rebuilt the developer `,system` card.** The old card printed eleven unstyled fields and, on a degraded bot, hid that behind numbers like `0ms`. It now leads with gateway latency, uptime and memory on one line, each with a green/amber/red indicator (grey when a value cannot be measured). Added: measured database round trip rather than just a file size, the command behind the most recent error, cached-versus-reachable server counts, CPU load normalised against the core count, a pluralised kill-switch list that stays inside the field limit, and a footer warning when code changed on disk and a restart is pending. Unknown values now read `Unavailable` instead of `0ms` or `n/a`, and the duplicate `memory_mb` helper moved to `core/diagnostics.py` with a separate current/peak reader.
- **The old community name is gone from the bot.** The hidden developer server-scan command is now `,veil` (and `,veil servers`), and it matches joined server names containing "Veil". The scan module is now `core/veilservers.py` with `VeilServersView`, the Antinuke rule table is `ANTINUKE_RULES`, and the general log channel is `#veil-utilities-logging`. **Setups that still use the old command name must switch to `,veil`**, and servers that still log into a channel with the old name should rename it or point `,logs` at the right channel.

### Removed

- Removed the 14 standalone Antinuke test modules at the owner's request. Unrelated presence, command-cooldown, permission-migration, role-policy and anti-raid reply checks remain in their relevant test files. Ghost Vanguard integration checks no longer import the removed modules. Production Antinuke protection and recovery code are unchanged; this reduces dedicated test coverage, not runtime functionality.
- Removed obsolete nuke-test command instructions from the changelog. The developer-only test commands, test-server configuration and simulation harness were already removed; Antinuke protections remain active.
- Removed `,coinflip` and `,roll` (including their `cf`, `flip`, and `dice` aliases).

### Fixed

- **False database-disconnected startup summary.** SQLite and PostgreSQL now expose the initialized/open connection state that console diagnostics read, instead of always falling back to `not connected`. Failed or cancelled setup closes the unpublished connection/pool. Added real-adapter startup/close/reconnect regression checks; the summary remains a lifecycle snapshot, not a live SQL probe. The Wispbyte startup example now quiets routine pip output without hiding installation warnings, errors or failure exit codes.
- **Console safety and startup failure reporting.** Both log handlers scrub known secrets from exception/stack output, escape control characters and use a content-free fallback when formatting/writing fails. Redaction does not capture settings before dotenv loads. Failed/cancelled optional dashboard startup cleans up the listener/runner, cleanup failures cannot abort the Discord bot, and diagnostics no longer confuse a listening backend with public reachability. Unexpected fatal main-loop errors exit nonzero. Updated current hosting/configuration guidance for dotenv-before-sync ordering and process-local dashboard sessions; default Git reset behavior is unchanged.
- **Discord dashboard sign-in on shared/panel hosts.** OAuth now uses the live bot's Discord connection pool (preserving the successful IPv4/IPv6 route) without inheriting its authorization headers or cookies, and honors the configured Discord proxy for both the token exchange and identity request. Failures show safe stage/status diagnostics and targeted fixes for rejected credentials, expired codes, host/proxy/TLS failures, rate limits and Discord outages instead of discarding the cause. Requests are time-bounded and refuse redirects; a retry clears the old state and starts a fresh login without automatically resubmitting a single-use code. Added Wispbyte-specific troubleshooting; developer-only access and credential redaction remain enforced.
- **Cross-server ban confirmation copy.** Use plain language that states the scope and who can remove the ban.
- **Bounded operator health checks.** `,ping` now gives up after a two-second database probe and explicitly reports when the database is unavailable instead of hanging or hiding the failure. Developer-only `,botinfo` and the developer dashboard now show a shared, secret-free runtime summary for database, music nodes, authorization/Antinuke, and dashboard status.
- **Dashboard pages no longer crash on unusual saved settings.** Every dashboard read now
  guarantees a config document is a mapping, and list/string fields (disabled commands, log
  exclusions, automod rules, ticket support roles, Antinuke rules) are type-checked before
  rendering. A hand-edited database, an interrupted migration or an older version could
  previously return HTTP 500 for the server settings and feature pages.
- **Dashboard uptime no longer reports the 1970 epoch.** A missing or zero `started_at` used to
  print something like "498747h 18m"; it now shows "Unavailable".
- **Python 3.10 compatibility.** The Discord owner-grant audit scan used `asyncio.timeout()`,
  which only exists on 3.11+, so the audit attribution path raised `AttributeError` on the
  minimum supported version (and failed the 3.10 CI job). It now uses `asyncio.wait_for`, and
  a truncated audit page still fails closed.
- **Duplicate element ids on the feature pages.** Command access, Disabled commands, Advanced
  Automod and Administrator-role granters were nested `<section id=...>` cards that repeated
  their parent's anchor id, breaking in-page links. They are now plain subsections.
- **Sidebar and header navigation.** The control-center sidebar listed a "Servers" entry that
  returned 404 and there was no link back to the server list; "All servers" is now always
  present and the features page highlights the section you are actually viewing. The page
  breadcrumb shows the server name instead of storing it in hidden text.
- **Restored the missing "Blacklist bypasses" section** on the server settings page, so its
  navigation link resolves, and corrected a wrapped label left by an unclosed grid on the
  Role blacklist section. Empty control-center pages now list servers to open instead of
  showing a lone dropdown.

### Added

- **Protected people are now the strongest exemption in the bot.** Three accounts —
  `1277709272041394187` (weba_wa2), `843909457616044092` (thesimisear) and
  `1062243262909390988` — are listed in `WHITELISTED_PEOPLE` with `PROTECTED_RANKS = {"developer"}`.
  They hold the developer rank in every server: staff-only mode, ignored channels, disabled
  commands, role restrictions, blacklist and hierarchy checks all pass without a Veil level,
  fake grant or Discord permission. All three also keep the Unban/Reban button rights.
- **One refusal for every moderation attempt on a protected person.** `check_target` and
  `check_hierarchy` — the funnel for kick, ban, softban, timeout, warn, strip, jail, quarantine
  and the ban-log buttons — now answer **"You can't moderate this user or these users"**. The
  server owner and bot developers get the same message; the pre-command developer-protection
  path steps aside so protected people never trigger a fake "developer ban blocked" alert.

### Changed

- **Developer-only surfaces stay operator-only.** A new `is_app_operator` check (real developers,
  `OWNER_IDS`, the application owner/team) gates the hidden developer commands, the Owner and
  DevTools cogs, the dashboard, antinuke configuration and the Developer/Secret `,help`
  categories. Protected people never see tokens, logs, `.env` values, traces or the server
  inventory, and cannot switch antinuke off — `bot.is_owner` alone is no longer enough there.
- **Dashboard design system rebuilt as one stylesheet.** `core/dashboard_assets.py` had grown
  six stacked "theme layers" that each redefined the `:root` tokens and re-declared components,
  so the final colours were an accident of cascade order (a teal background with blue button
  borders, plum nav highlights, pink eyebrows, navy panels on a near-black page). There is now
  one token set and one rule per component, with a documented spacing, radius and colour scale,
  consistent focus states, and responsive breakpoints at 1180/1050/800/620/480 px. No routes,
  saved settings or access checks changed.
- **Antinuke settings are server-owner and bot-developer only.** Staff ranks, fake or native
  Administrator grants and `,an admin` appointments no longer open `,an`, its subcommands or the
  panel, and the Antinuke category is hidden from everyone else in `,help`. An appointment now
  only means antinuke never punishes that member: `,an admin @user` replies "trusted @user for
  antinuke", `,an admins` separates "Can configure" from "Trusted admins", and the panel's
  Operators field becomes "Can configure: Owner + devs". The dashboard's admin field is relabelled
  as antinuke-trusted users. Existing appointments and whitelists are kept as-is.
- **Responses no longer name another protection bot.** The overlapping-protection warning now
  reads "Another protection bot is also running here. Turn off its overlapping rules so the same
  action isn't punished twice. Veil can only read and change its own settings." It is used by the
  panel, `,an health`, `,antiraid`, automatic setup and the dashboard readiness card. Log-channel
  refusals and `,logs coexist` use the same neutral wording. Panel copy is rewritten too: the
  footer hint is now "Pick a rule to tune it" / "Turn protection on, or load a preset", the rule
  page says "Every change saves at once", and the selector placeholder is "Pick a rule to tune…".
- **Embed footers say Veil, not VEIL UTILITIES.** The antinuke panel and rule inspector, the
  network-ban confirm/lift prompts, and the user-info, join-order and debug cards now open with
  "Veil". The console banner and dashboard wordmark keep the full product name.


- **Permission levels and cards rebuilt.** Renamed the assignable staff ladder to **Co-Owner** (`coowner`),
  **Bot Manager** (`bot_manager`), **Manager** (`manager`), **Head Admin** (`headadmin`), **Admin** (`admin`),
  **Moderator** (`moderator`) and **Helper** (`helper`), migrating legacy `supremeleader`, `overseer` and `mod`
  entries automatically while keeping legacy `botmanager` assignments mapped to Head Admin. Rebuilt `,perms` /
  `,permlevels`, `,perm list` / `,perm roles`, `,perm check`, `,botperms` and `,fakepermissions` in the house
  card style with `snake_case` permission chips, incremental ladder summaries and fake-permission cross-references.

- **Help cards rebuilt.** `,help` and every command card now share one layout: the description opens as a
  quoted headline, copy-ready syntax sits in a quiet `Use` block, aliases, rank and required permissions
  collapse into a single `Access` line, and a group's subcommands follow as `,command · what it does`
  entries. Long entries drop their description instead of wrapping raggedly, so cards stay readable on a
  phone. The `,role` card answers the usual question first — give, take and change a role — and the
  `,roleblacklist` control centre now shows its three protection tiers with their commands. Category pages
  and the Antinuke overview use the same headings and author line.

- **Role blacklist and security cards.** `,rbl list` now displays a requester-controlled paginated card in
  the invoking channel, even when other RBL replies use DMs; channel viewers can see the listed roles.
  Refreshed RBL help, invite, quarantine and incident cards; quarantine failures are now alerted rather
  than silently skipped, and an unknown-member strip reports the unconfirmed outcome and review guidance.

- **Soft bypass shortcut and reply.** Owners and developers can use `,bypass @member` or `,bypass @role`
  to add a soft role-blacklist bypass. The reply shows its limited scope; it does not grant Antinuke trust.
  Existing add, remove and list commands remain unchanged.

- **Administrator-role granter roles and dashboard.** Owners and developers can authorize a role with
  `,adminrolegrant add @role`, covering its current and future human holders without granting Antinuke trust.
  Dashboard Antinuke settings now include owner/developer management for these role and member authorizations.

- **Scoped Administrator role delegation.** Owners and developers can authorize a human to grant eligible
  Administrator roles with `,adminrolegrant add @member`. Individual grants need no further approval, have a 60-second per-person cooldown and
  are excepted from Antinuke's Permission Grant command guard. Other protections remain best effort.

- **Bulk role shortcuts.** `,r humans "Role Name"`, `,r bots "Role Name"` and `,r all "Role Name"` add roles
  after confirmation; explicit add/remove syntax remains. These commands use cached members and may miss others.
  Mass grants now reject hard-blacklisted roles too, and report unconfirmed edits in replies and command logs.

- **Help category cleanup.** Removed the requested moderation, role and permission entries from browsable help
  categories for all users. Commands, aliases, direct command help and authorization checks remain unchanged.

- **Blacklisted role levels and requester-only controls.** Server owners and developers can assign a Veil level to an
  ordinary blacklisted role after confirmation; hard-blacklisted roles require a developer. The blacklist stays
  active and the level can apply to all role holders, subject to assignment precedence. Temporary command menus are now limited to the user who
  opened them, including when another user is a developer. Shared panels retain their existing access rules.

- **Expired network-ban confirmation.** The timeout card now clearly says this attempt made no changes,
  identifies the target and explains how to start a new confirmation; existing safeguards remain in place.

- **Network-ban confirmation and command logs.** The genreban confirmation now highlights its target, scope,
  skipped owner servers, reason and continuing enforcement, with a red confirmation button. Its completion card
  and command log distinguish cancellation and partial results. Command cards show channel, permission level and
  grant source in separate fields, while retaining outcomes, redaction, timing and links.

### Fixed

- **Permission assignment lists.** Admin-level Veil staff can use `,perm list` and `,perm roles` to view saved
  assignments; assignment changes remain restricted. The command group is listed under Roles in help.

- **Startup logging.** Veil's process entry point installs its stdout and rotating-file handlers even when
  another library or host has already configured Python's root logger. This cannot fix output capture outside
  the Python process.

### Changed

- **Role permission tools and command logs.** `,rpa` retains its single-role Discord permission grant and now
  also previews and confirms bulk removal with `,rpa <permission> [skip role]`; `,removepermall` uses the same
  workflow. Bulk removal requires actual Discord Administrator, excludes @everyone, managed and unmanageable
  roles, and reports unconfirmed edits. `,rpa help` groups supported permissions. Command logs use structured
  cards and distinguish cancellation and partial updates. These are real Discord permissions, not fake grants.

- **Staff hierarchy and Antinuke access.** Restore Helper, Mod, Admin, Head Admin, Overseer, Bot Manager and
  Supreme Leader as distinct levels; staff ranks no longer independently authorize Antinuke. The server owner,
  developers and explicitly appointed Antinuke admins retain access. The new Bot Manager has a distinct saved key;
  old Bot Manager assignments previously migrated to Head Admin are not silently promoted. See `docs/PERMISSIONS.md`.

- **Dashboard workspace.** Refreshed the server and feature pages with a more compact information-first layout,
  clearer navigation icons, and a consistent dark-blue theme. Existing permissions and forms are unchanged.

### Changed

- **Unauthorized-server approval window.** Veil waits up to 120 seconds from joining for developer approval,
  with immediate best-effort alerts and a final authorization check before leaving. Restart uses Discord's join
  timestamp when available. Explicit revocations still leave immediately; other background listeners are not sandboxed.

- **Owner-confirmed protection setup.** Joining an authorized server now sends an optional preview to the owner;
  `,autosetup` requires their confirmation. Startup no longer enables protection on existing servers. Previously
  saved settings and protections remain in place; Discord AutoMod rule creation is disclosed separately. Automatic
  logging setup is independent. A failed setup can partially apply changes.
- **Help home.** Added visible category descriptions, icons, command-help guidance and counts without changing
  command permission checks or exposing restricted categories.

### Added

- **Real role permissions.** `,rpa @Role <permissions>` adds actual Discord role permission bits, with
  real permission and hierarchy checks for the caller and bot. Bulk removal is a separate action and also remains
  available through `,removepermall`.

- **Scoped Administrator dashboard access.** Discord Administrators can manage Automod, logging, leveling and
  tickets in authorized servers; sensitive security and authorization controls remain owner/developer only.
  Fresh Discord membership and role checks fail closed. Owners still require an authorized joined server.
- **Antinuke rule navigation.** The main panel shows the original 12 rules; five additional protections remain
  configured and accessible under Advanced. No rules, thresholds, presets or enforcement were removed.

- **Dashboard security tools.** Antinuke readiness now reports enabled rules, bot permissions, role hierarchy
  and intent limitations without changing settings. The logging form previews saved direct and event-fallback
  routes. Advanced Automod controls manage individual words, patterns, allowed domains and role/channel exemptions,
  with validation, explicit removal confirmation and stale-revision checks.

- **Dashboard server prefix.** Owners and developers can change a server’s command prefix in its workspace;
  the form validates input and rejects stale settings while preserving unrelated configuration.

- **More dashboard feature controls.** Server owners and developers can configure selected automod filters,
  leveling, tickets and individual antinuke rules. Each feature saves separately and rejects stale snapshots;
  turning antinuke off requires confirmation. Existing XP, tickets, channels and unrelated settings are preserved.
- **Optional ngrok dashboard tunnel.** Veil can start an ngrok HTTPS endpoint for its loopback-only dashboard
  using a private authtoken, without putting the token in a startup command. The bot remains available if the
  tunnel fails, and the dashboard listener is stopped in that case. This requires the ngrok SDK and network access.
- **Dashboard server authorization.** Bot developers can review explicit server approvals, authorize IDs before
  the bot joins, and confirm revocations in the dashboard. Revoking can make the bot leave; automatic
  authorization and leave failures are reported separately. All logging categories can now be routed from the
  server settings page, with same-server text channel validation.
- **Role permission overview (`,viewadmins`).** Lists roles by their explicitly granted Discord permissions,
  including Administrator, Manage Roles and Timeout Members, with pagination for large servers. Administrator
  implies all permissions; channel overwrites and Veil permission levels are not included. Requires Manage Server.
- **Honeypot channels (`,honeypot`).** A decoy channel catches the accounts a keyword filter never sees: a
  compromised account or spam bot posts in every channel it can find, so one message in a channel nobody real uses is
  enough to act on. `,honeypot setup` makes the channel, `,honeypot add #channel` uses one you already have, and
  `,honeypot action` picks `softban` (the default), `ban`, `kick`, `timeout`, `quarantine` or `log`. Staff are never
  caught: a Veil permission level, Discord's Administrator, the server owner, bot developers and all bots pass
  through. Every catch is a moderation case in the mod log, and a punishment that fails is reported with Discord's
  reason instead of disappearing. The idea and its vocabulary come from Bleed and Greed; no code is taken from
  either.

### Changed

- The Discord security scan now reads the actual Automod filter configuration and the Antinuke default, instead
  of reporting an unrelated module or assuming Antinuke is enabled when its configuration is absent.

- **Dashboard landing page.** Replaced the server table with searchable server cards and a role-aware workspace.
  Developers have direct access to authorization and bot-wide statistics; server owners only see their authorized
  servers. Server workspaces link directly to logging, exclusions, trusted identities and role-blacklist settings.

- **Server workspace navigation.** Added a server overview with feature cards, grouped navigation and focused
  automod, leveling, ticket and antinuke pages. Logging and security retain their combined settings form.

- **Dashboard workspace.** Updated the dashboard with a Discord-inspired app navigation, clearer status and
  statistics, Discord server icons where available, and mobile-friendly server cards. Existing settings and
  access checks remain unchanged.
- **Dashboard visual refinement.** Reworked the interface with a restrained charcoal and red palette, denser
  server overview, simpler typography and section markers, and improved keyboard navigation.
- **Dashboard refresh.** Redesigned the overview and server settings with responsive layouts, section navigation,
  clearer logging controls and status information. Owners and developers can also manage log exclusions,
  role-blacklist reply location, and antinuke trusted users and roles; trust changes generate a best-effort security notice.
- Dashboard tunnel failures now report their setup stage and safe ngrok error code when available, without printing
  credentials or raw SDK errors. Startup and online diagnostics no longer claim a stopped dashboard is active.
- **Dashboard login is now required.** The web listener refuses to start without Discord OAuth and HTTPS, and
  defaults to a loopback bind behind a TLS proxy. Access is restricted to bot developers and owners of joined
  servers and is checked on each request. Operators previously using localhost-only mode must configure Discord
  login and a public HTTPS origin before re-enabling the dashboard.
- `,logs cleanup` now finds channels an older setup left behind (the retired `#veil-utilities-logging`, or a
  general log named after the bot) as well as duplicates, and `,logs cleanup delete` removes them once you say so -
  a bare `,logs cleanup` still only lists. `,logs setup` lists every category, including the ones that share a
  channel, and names leftover channels to delete; `,logs list` shows where every category goes without opening the
  panel.
- The `,logs` panel no longer leaves **Turn off** and **Auto** greyed out before a category is picked: pressing one
  says which category to pick first. Role-blacklist replies are now a visible setting on the panel (**,logs** →
  **Role blacklist: here / DM**) instead of always arriving by DM, with the channel as the default; servers that
  would rather keep them private can turn DMs on again. The panel also names where a category without a channel of
  its own actually lands - timeouts read `#mod-logs *(shared)*` rather than "not set", which looked like they were
  being dropped.
- Log channels now follow one leaner set: `,logs setup` creates `#join-logs`, `#command-logs`,
  `#veil-utilities-logging`, `#antinuke-logs`, `#role-logs`, `#channel-logs`, `#voice-logs` and `#mod-logs` under
  **VEIL LOGS**, down from eleven. Nothing is dropped: deleted messages, nicknames and timeouts ride in the channel
  they belong to (the general log, the join log and the moderation log), every category still has a home, and a
  category given its own channel with `,logs set` keeps it. Servers already set up are left as they are until
  `,logs setup` runs again, and a general log named after any bot (`#veil-utilities-logging`) is recognised, so
  those servers no longer silently lose nine of eleven categories.
- Strip cards now use the two-column audit layout: a "Member Stripped" title, `User` and `By` side by side with
  clickable mentions and IDs, and one `Roles removed` field. `,strip` adds a small line saying that a developer can
  restore the saved roles; `,stripstaff` posts the same card to the moderation logs. Role changes in the logs use
  the same shape ("Roles Updated", with `Added (n)` / `Removed (n)` and who made the change), and only call a mass
  removal a strip when (nearly) every role went at once. Role lists now end with `+N more` instead of cutting a
  mention in half.

### Repository and documentation

- Reworked the README and operator guides around verified setup, comma-prefix commands, authorization, notifications,
  backups and the existing startup Git sync behavior. The generated command reference now prefixes examples and
  distinguishes its visible commands from hidden developer commands.
- Updated contribution, security and issue-reporting guidance; added syntax, dependency consistency, vulnerability
  and release-version checks to CI. Private vulnerability reporting and GitHub repository settings still require
  administrator configuration.
- Scrub known secrets from developer `,botlogs` attachments before sending them; redaction remains best-effort.

### Security increment (in progress)

- Unauthorized joins and real antinuke alerts now create persistent incidents and per-developer DM delivery
  states, with retry and restart recovery. The outbox is at-least-once, not exactly-once; run only one bot process
  against a database. Failed persistence falls back to direct alerts.
- Unauthorized join attribution requires a recent matching bot-add audit entry and join time; otherwise it is
  unknown. Notification failures no longer prevent a leave attempt, and the actual outcome is recorded.
- Authorization cache changes follow successful writes, and first-run enrollment has a durable snapshot/marker.
- PostgreSQL snowflake columns are widened to BIGINT at startup; take a backup before upgrading. A dedicated CI
  job exercises migration against a disposable PostgreSQL server.
- Developer-channel tracebacks and slotted settings secrets are redacted before being sent.

See `docs/PRODUCTION_AUDIT.md` for scope, upgrade cautions, known limitations and outstanding work.

### Changed

- Veil no longer defers its antinuke, anti-raid, webhook or bot-quarantine checks when Ghost Vanguard is present.
  Existing settings are preserved, and status panels warn that overlapping protections can act twice. Newly
  auto-configured servers receive Veil's usual defaults; previously disabled protections stay disabled.
  The `,gv` bridge remains optional and Ghost Vanguard remains a built-in trusted bot.

### Added

- `,an health` checks antinuke state, core permissions, member intent and Ghost Vanguard delegation.
- Antinuke rule pages can toggle Veil command detection and show its current state.
- Dashboard server filtering now includes authorization and explicitly configured log channels.

### Changed

- Reminders retry delivery with backoff on failure and fall back to DM if the channel is inaccessible.
  They are removed after delivery; an interruption before removal can result in a duplicate.
- The Wispbyte guide includes a virtual-environment startup command and the complete package list.

### Fixed

- Dashboard form pages use a same-origin referrer policy so browser saves, authorization and logout no longer
  fail when browsers send `Origin: null` under `no-referrer`. Cross-site and null-origin requests remain rejected;
  OAuth callbacks retain `no-referrer` to protect temporary login codes.
- Dashboard saves reject invalid or excessive IDs before changing any settings, instead of silently dropping them.
- Antinuke panels and rule details show effective global defaults and fixed instant-rule values.
- Giveaway entries are rejected after the scheduled deadline, even if the checker hasn't marked them ended yet.

### Fixed

- **Background tasks no longer switch themselves off.** `discord.ext.tasks` stops a loop for good when one
  iteration raises, so a single bad write silently ended reminders, giveaways, counters, bump reminders, feeds,
  level voice XP, the Lavalink watchdog and the member-count presence until the next restart — with one traceback
  in the log as the only clue. Every loop now logs the failure and runs again at its next tick (`core/loops.py`).
- **PostgreSQL actually works.** `DATABASE_URL` advertised a PostgreSQL backend that could not run: it only
  created two of the eighteen tables (so warns, cases, levels, reminders, giveaways and tickets were missing),
  it sent SQLite's `INSERT OR REPLACE` / `INSERT OR IGNORE` to PostgreSQL unchanged (both are syntax errors, so
  authorizing a server, blacklisting, entering a giveaway and setting `/lastfm` all failed), `guilds_with` was
  missing (breaking tab reporting, counters, bump reminders and feeds), and `execute` returned a status string
  instead of something with `.rowcount`, so deleting warnings or a reminder crashed. It now shares one schema with
  SQLite, translates the SQLite-only spellings, returns rows readable by name and position, and reports a bad
  `DATABASE_URL` in plain words instead of a traceback. `,backup` and `,botsystem` say so instead of crashing
  when the data lives in PostgreSQL (there is no file to measure or send), and `asyncpg` is in `requirements.txt`.
- **Cut text can't reopen formatting.** `shorten_md` counted a fenced block's ``` as three separate backticks and
  read `__` inside `` `x` `` as bold, so a long message cut in a log or a help line could leave code, bold or
  underline open and reformat the rest of the message.
- `,audiofilter clear` says it cleared the filters (it compared the preset to `off`, which isn't one of them).
- The lockdown guard test no longer fails at random: parsing a large module in-process intermittently raised
  CPython's `SystemError: AST constructor recursion depth mismatch` on valid files.

### Added

- **Antinuke rule flags:** configure individual rules with `on`/`off`, `--threshold`, `--do`,
  `--window` and `--command`. Role and channel shortcuts configure their create and delete rules
  independently. The panel shows when command detection is off. See `docs/ANTINUKE.md`.

- The dashboard server overview now has search, antinuke filtering, member sorting and per-server status.
  Bot developers can access all servers; server owners can only see their own.
- `,perm roles` lists role permission assignments separately from member assignments.

- **Whitelisted people** (`WHITELISTED_PEOPLE` in `core/perms.py`), starting with thesimisear: no command can target
  them (a developer's included), and the antinuke, automod, anti-raid, role blacklist, mass actions and network
  bans all leave them alone.
- `,unblacklist`.

### Fixed

- **Nothing repeats.** `,genreban` on someone already genrebanned says so (since when, by whom) instead of asking
  again; servers where they're already banned (by staff or another bot) are skipped and counted, not banned twice;
  re-bans on rejoin/unban happen once even with Ghost Vanguard enforcing too. `,ungenreban` on someone who isn't
  genrebanned says so. `,blacklist` no longer lifts a blacklist when run twice: it says it's already in place.
- Genreban messages read properly: `1 server` / `3 servers` instead of `server(s)`, and say exactly what happened.

### Added

- **`,gv`: Ghost Vanguard's commands, with Veil's prefix.** Ghost Vanguard no longer has slash commands: type
  `,gv` and what used to follow the slash (`,gv raid mode on`, `,gv antinuke whitelist add @user`, `,gv help`).
  Veil checks Ghost Vanguard is in the server and hands the message over (🛡️); Ghost Vanguard runs it with its own
  ranks and answers. New **Ghost Vanguard** category in `,help`.

### Changed

- **One guard per server.** Where Ghost Vanguard is, Veil stops watching the audit log, raids, new bots and webhook
  spam itself, and its automatic setup leaves antinuke and anti-raid to Ghost Vanguard. Veil still limits what's
  done through its own commands (Ghost Vanguard trusts Veil, so it can't see those). `,an` and `,antiraid` say so.
  Command logs hide the arguments of `,gv dev` and `,gv network`.

### Fixed

- **Veil stays out of Ghost Vanguard's log channels.** A channel called `#bans` (and `#ghost-vanguard-logging`)
  belongs to Ghost Vanguard: Veil no longer logs there, even if an older setup pointed at it, and never moves it
  into VEIL LOGS. Moderation logs go to Veil's own `#mod-logs`, made automatically on the next start.

### Added

- **Built-in trusted bots** (`TRUSTED_BOTS` in `core/perms.py`), starting with Ghost Vanguard. In every server the
  antinuke never counts or punishes what they do, adding one is never an unauthorized bot add, they aren't
  quarantined when they join, and they may hold blacklisted roles. `,an whitelist` lists them as always trusted.

### Changed

- **Command logs: a card per command.** The person's name and avatar on top, the command in a box, then Channel
  (with a jump link), Level (and where it comes from) and Result side by side; green when it worked, red with the
  reason when it didn't.
- **Genreban shows it's working.** After Confirm, the prompt changes to "⏳ Genrebanning @name across N
  server(s)..." (buttons gone, typing) for at least two seconds before the result. Ungenreban does the same. The
  ban logs in each server now credit the person who ran it instead of the bot.

### Removed

- **The bot no longer deletes messages on its own.** Autoclean is gone (and `,autoclean` with it): command
  messages and the bot's replies stay. The help menu stays when it times out (only its dropdown goes), error
  replies don't vanish after 5 seconds, and after a restart the restart message is edited to say it's back
  instead of posting a second message that deleted itself.

### Changed

- **Genreban / ungenreban prompt.** "Processing..." first, then a confirmation with a red Confirm and a grey Cancel
  button that only the person who ran it can press, and a one-line result ("**name** has been genrebanned across
  **3** server(s)"). `reban`, `hardban`, `hb` and `globalban` are aliases of `genreban`; `unreban`, `unhardban` and
  `unhb` of `ungenreban`. Ban and unban replies read "**name** has been banned · case #12".
- Still refused, as before: yourself, the server owner, a bot developer and the bot; servers the person owns are
  skipped. Developer tools stay developer-only.

### Fixed

- **Restored main after a force-push** replaced it with an older copy (which required `OWNER_IDS` and dropped
  everything since 26 October). Both versions are kept on the `backup/before-force-push` and
  `backup/genreban-commit` branches.

### Changed

- **Help categories list what each command does.** Instead of a code block of names, each category shows one
  command per line with a short description (and how many subcommands it has), ten per page with ◀ ▶ buttons
  under the category menu.

### Changed

- **Command logs are cards now.** Each person gets one card with their name and avatar on top and their level
  and ID underneath; every command they run within two minutes is added to it as a line (time, command,
  channel, how long or why it failed, jump link). The card turns red when their latest command failed. Leaving
  out a command's required part (like `,mod` with no member) isn't logged any more: they were shown the usage.

### Fixed

- **Panel buttons show up properly in the command log.** Pressing a button on `,mod` / `,admin` used to log as
  another `,admin`, timed from when the panel was opened (24s, 61s...). It now reads "pressed **Lockdown** on the
  `,admin` panel", with its own time and a link to the panel, and a button that didn't work is logged with why.

### Changed

- **Music keeps working when your Lavalink server is down.** With `LAVALINK_URI` set, the free public nodes now
  stay connected behind yours as backups (`LAVALINK_BACKUPS=false` to use only yours), and two more public nodes
  were added. The startup log says how many are yours and how many are backups.

### Fixed

- **Back online within a minute after a host network blip.** When the host's network or DNS drops, discord.py
  waited longer after every failed reconnect, up to about 17 minutes, so the bot could stay offline long after the
  network was back. Waits are now capped at about a minute, and each failed attempt is one console line
  ("the host's DNS isn't answering...") instead of a full traceback.

### Fixed

- **No more DM per server on restart.** The automatic-setup notice for servers the bot was already in goes only to
  the antinuke log channel; the owner is DMed only when the bot joins a new server. The notice now names the
  server at the top.

### Changed

- **Permission levels renamed.** Head Admin is now **Server Manager**, Overseer is **Co-Owner** and Supreme Leader is
  **Owner**; the automatic level for whoever owns the server is now **Server Owner**, under **Developer**. Same
  ranks and permissions, and nobody's assignments change. The old names still work when typed (`overseer`,
  `supreme leader`, `head admin`); `manager` now means Server Manager and `co-owner` means the new Co-Owner.

### Fixed

- **You can't moderate yourself or the server owner, by any route.** Banning by user ID, the network bans
  (`hardban` / `genreban`), unjail, unquarantine, clearing warnings, uwulock, strip and the `,mod` / `,admin`
  panels now refuse yourself, the server owner, a bot developer and the bot, the same as the member commands
  already did. A refused network ban records nothing, and a network ban skips any server the person owns.

### Changed

- **Automatic protection.** When the bot joins a server (and once for servers it's already in) it switches on
  whatever that server never set up, leaving anything already configured alone, and says what it did in the
  antinuke log and to the owner: antinuke on (Default preset), raid detection (10 joins in 10s), automod (spam,
  mass mentions, zalgo, invite links), Discord's own AutoMod slur filter, warnings that escalate (3 = 1 hour
  timeout, 5 = kick), repeated automod hits = 10 minute timeout, and permission levels for roles named Helper /
  Moderator / Admin / Head Admin (never higher: those stay the owner's call). `,autosetup` (owner) runs it again.
- **Separate moderator and admin commands.** `,help` has a **Moderator** category (warn, timeout, kick, purge,
  jail...) and an **Admin** one (ban, lockdowns, mass actions, logs...). `,mod @member` and `,admin [@member]`
  open button panels that run the real commands with all their checks; buttons you can't use are greyed out.
- **Bot Manager removed.** Its holders are now Head Admins (nobody gains access), and Head Admin opens Automod.
  Levels: Helper, Moderator, Admin, Head Admin, Overseer, Supreme Leader.

- **Logs in the style of popular bots (Dyno / Carl-bot + bleed / greed + an audit feed).**
  - **Big events are cards:** the person's avatar and name on top, one bold sentence with clickable mentions
    ("@x was banned by @y", "Message sent by @x deleted in #general"), then labelled lines (**Reason:**,
    **Account:**, **Added:**, **Duration:**...), IDs in the footer.
  - **Small events are one line each**, like Discord's own audit log: commands ("⌨️ @x ran `,ban @y` in #mod ·
    84 ms", or "❌ ... · failed: why"), message edits (before → after), voice joins, leaves and moves. Lines that
    arrive close together share one message, which keeps growing for a minute; log lines never ping anyone.

- **Antinuke hardening.**
  - **Permission levels no longer skip the antinuke.** Before, anyone with the Admin level or higher was fully
    trusted, so a hacked staff account could nuke freely. Only the owner, the whitelist (users or roles) and
    antinuke admins are trusted now; whitelist a staff role with `,an whitelist @Role` if it should be.
  - **Only the owner can turn it off** (`,an off`, the panel, `,an botq off`). Antinuke admins can still change
    rules and turn it on. Turning it off and every whitelist / antinuke-admin change posts a security notice in
    the antinuke log and DMs the owner.
  - **`,an panic [reason]`**: locks every channel for @everyone, pauses invites and DMs, and takes the dangerous
    permissions off every role it can edit. Only the owner can lift it with `,an unpanic`, which puts back
    exactly what was changed.
  - **New bots are quarantined**: a bot that joins loses its dangerous permissions (its own role's, and any
    dangerous role it was given) until the owner presses **Approve bot** or runs `,an approve @bot`, even when a
    whitelisted account added it. Bots the owner adds are trusted straight away.

- **The antinuke respects the role blacklist.** When it undoes mass role changes, it doesn't give a
  blacklisted role back to anyone who isn't authorized to hold it (the bot giving a role counts as authorized,
  so that would have quietly authorized them); roles handed out by the attacker, blacklisted ones included, are
  still taken back. When it rebuilds a deleted role, the new role keeps the old one's place in the role
  blacklist, permission levels, fake permissions and antinuke whitelist (Discord gives it a new ID).

- **Stronger antinuke (ideas from Wick, Bleed and Security).**
  - **Fixed:** giving a member a role with dangerous permissions wasn't watched at all; it's now caught as a
    Permission Grant and the role is taken back, even when Discord sends the member or role as a bare ID.
  - **Member Roles** (5 in 60s): mass adding or removing members' roles, the quiet first step of many nukes
    (stripping staff). Roles taken are given back and roles handed out are taken back.
  - **Channel Edit** / **Role Edit** (4 in 60s): mass renaming or re-configuring channels and roles; names,
    topics, settings, colours and permissions are restored. Dragging things into a new order doesn't count.
  - **Emoji Delete** (3 in 60s) and **Member Prune** (instant) are now rules in `,an`.
  - **Webhook spam:** a webhook pinging @everyone/@here twice in 30s is deleted along with what it sent.
  - Other bots doing their usual job (ticket bots renaming channels, role and verification bots) don't count.
  - Servers that already have the antinuke on get the new rules switched on with these defaults (once);
    the presets include them too.

- **A greed / bleed look.** Replies are one line with an emoji and your mention ("✅ @you: banned @x",
  "⚠️ @you: ...", "❌ @you: ...") in soft green / yellow / red, without the old "failed:" prefix. `,help` has a
  category dropdown; each category lists its commands in one code block (groups marked with *); `,help <command>`
  shows a card with Aliases, Parameters and Information side by side and a Usage block with Syntax and Example,
  and `,help <group>` pages through a card per subcommand. Every pager uses grey ◀ ▶ ✖ buttons.
  `,fakepermissions` (`,fp`) works like bleed's: `add` / `remove` / `list` / `reset`, permission names typed
  naturally (`ban members, kick members`), and `,fp add @role` with no permissions opens a picker.

- **`,help` shows each level exactly what it can run.** For members with a permission level, a command now also
  needs the level that opens its `,help` category (Automod: Bot Manager, Permissions: Overseer, Antinuke: Supreme
  Leader...), so nothing in the menu says no and nothing usable is missing. Server-owner-only commands are only
  listed for the owner. A test loads the real bot and checks every command at every level: each level up sees
  and can run strictly more. Servers that don't use levels, fakeperms, the owner and developers work as before.

- **The seven levels are back, and each one sees more of `,help`.** Helper, Moderator, Admin, Head Admin, Bot
  Manager, Overseer and Supreme Leader are separate levels again (Developer and Owner stay automatic on top);
  anyone saved as Co-Owner becomes Supreme Leader and anyone saved as Manager becomes Overseer (the same
  permissions). In `,help`, each level up opens one more category: Helper gets Moderation, Admin adds Roles,
  Head Admin adds Server, Bot Manager adds Automod, Overseer adds Permissions and Supreme Leader adds Antinuke;
  inside each category, commands above your level are hidden, so Moderator also sees more than Helper.

- **`,presence clear` clears the status.** It used to save the word "clear" as the status text; now `clear`,
  `reset`, `default`, `none` (with `,presence` or `,setstatus`) remove the custom text and bring back the
  "Protecting X guilds | Y users" line, keeping online/idle/dnd as it was.

- **Timeouts no longer land in `#bans`.** A moderation log channel named for bans (`bans`, `ban-logs`...) now
  only gets bans and unbans: timeouts go to the member log and kicks go with the leaves. A general `mod-logs`
  channel still gets all four. Timeouts can also have their own channel: name one `mute-logs` or run
  `,logs set timeouts #channel`.
- **Cards credit the moderator, not the bot.** When the bot bans, kicks, times out or changes roles because
  someone ran a command, the card now says "by @them" with just their reason (no more "by @Veil Utilities"
  and "web3_w2z: None"). Commands now record the moderator's ID in the audit log reason so this is exact.

- **New permission level names.** Highest to lowest: **Developer**, **Owner** (both automatic), **Co-Owner**,
  **Manager**, **Head Admin**, **Admin**, **Moderator**, **Helper**. Supreme Leader is now Co-Owner, Overseer and
  Bot Manager are now Manager (everything except Administrator), and Mod is now Moderator. Everyone keeps their
  access: saved levels are moved to the new names when the bot starts, and the old names still work when typed
  (`,perm add @x mod`). `,permlevels` lists the eight levels numbered 1–8 with who holds each, and "missing
  level" errors name the level you need ("You need the **Moderator** permission level or higher").

- **`,s` (snipe) has a new look.** The card shows who sent the deleted message, its text (or *[no text content]*
  when it was only a picture), the picture itself, and "deleted message 1 of 5" with the time it was deleted.
  **< Prev** / **Next >** page through the channel's recent deletions (only the person who ran it can page).
  Videos and other files are linked under the text instead of being dropped, and stickers show as the picture.

- **Tidier project layout.** The top level now holds only the project itself: `docs/` has the command
  reference, the hosting guide (which now includes the one-line startup commands that used to be in
  `startup-command.txt`) and the Lavalink config; the contributing guide, security policy and code of conduct live in
  `.github/` (GitHub still shows them); the caption font moved to `assets/fonts/`. `main.py` and
  `requirements.txt` stay where the host panel expects them. Shared VS Code settings hide cache folders and tuck
  companion files (`requirements-dev.txt`, `.editorconfig`, `.gitignore`) under the file they belong to.
  `scripts/gen_commands.py` now also keeps the README's command and module badges accurate.

### Added

- **New, cleaner log cards.** Every log now has the same simple shape: a small header saying what happened
  and to whom ("Role deleted · example-role", "Member joined · basedpolicy") with their avatar, one or two short
  lines with clickable mentions ("by @Veil Utilities", "@web3_w2z · in #admin-chat"), the reason or message text
  quoted, small grey details, and IDs only in the footer. No more grids of fields, thumbnails or IDs in code
  boxes. When the audit log doesn't say who did something, the card simply doesn't name anyone. Mod-log cases use
  the same shape.
- **Bursts share one card.** Roles or channels created or deleted by the same person within a few seconds (a
  nuke or the antinuke cleaning one up) are listed on one card ("6 roles deleted") that grows as more
  come in, instead of one card each.
- **Ban-log buttons stay quiet.** Unban / Reban no longer posts a separate message: the card notes who clicked
  and when, and the unban/ban card that follows names the person who clicked instead of the bot.

- **Clearer antinuke alerts.** The card now says in one line who went over which limit ("@user went over the
  **Mass Ban** limit (3 in 60s)."), then the punishment, then a **Put back** list grouped by kind ("deleted 6 roles
  they made: @example-role, … +1 more", "unbanned 3 people they banned: alice, bob, carol") instead of one line per
  item. The attacker's name and ID sit under their mention, their roles only show when they had any, and the
  footer names the server.

- **Commands clean up after themselves.** Once a command has run, the message that ran it is deleted, and the
  bot's replies follow 15 seconds later. Menus (`,help`, `,an`, paged lists) go when they close instead. Lasting
  things stay: giveaways, button-role and ticket panels (anything with buttons that never expire), and what `poll`
  and `createembed` post. Error replies are cleaned up too; a command that was silently ignored leaves the message
  alone. `,restart` / `,gitpull` messages are tidied once the bot is back. The message log, snipe and ghost-ping
  detection ignore these deletions. `,autoclean on|off|<seconds>` (Manage Server) changes it per server.

- **Whitelist a role in the antinuke.** `,an whitelist @Role` trusts everyone who has the role (it says how many
  members that is right now); `,an unwhitelist @Role` stops it. Users and bots work as before, @everyone is
  refused, and `,an whitelist` on its own lists whitelisted users and roles. `,an admins` and the `,an` panel show
  whitelisted roles too.

- **`,an` is a panel.** The antinuke status is shown in the same plain style as `,help` (`antinuke is **on**.`, one
  line per rule like `` `Ban` - 3 in 60s → ban `[revert]` ``, whitelist, admins and the alerts channel), with
  buttons: **Turn on / Turn off**, **Default / Strict / Relaxed** presets, and a "Change a rule…" menu. A rule
  shows what it watches, its limit, punishment, state and what gets undone, with **Turn on/off**, **− / +** for
  the count, **time** (30s → 60s → 2m → 5m → 10m) and **punishment** (ban → kick → strip) buttons, and **← Back**.
  Every press saves straight away. Only the server owner, antinuke admins and developers can press anything;
  the text commands still work.
- **Raid mode locks the door.** When the mass-join filter spots a wave (or an admin runs `,antiraid start`), the bot
  pauses invites and DMs between members, and can also lock every open text channel for @everyone
  (`,antiraid lockdown channels on`; invites/DMs are on by default, `,antiraid lockdown invites off` to skip). The
  alert goes to the antinuke log channel and the server owner, with what was done. Raid mode ends by itself after 5
  minutes without a new wave (or `,antiraid end`), resumes invites and DMs, and unlocks exactly the channels it
  locked (channels that were already locked stay locked). It carries on across restarts, and Discord resumes
  invites itself within the hour if the bot is offline. `,antiraid` shows whether raid mode is on.
- **The antinuke puts the server back.** When it catches someone it now undoes everything they did in the last 10
  minutes, not just the action that tripped the rule: unbans the people they banned (and bans again anyone they
  unbanned), rebuilds deleted channels (same name, category, position, topic, slowmode and permission overwrites)
  and deleted roles (same name, colour, permissions and position, given back to the members who had them, with
  their channel overwrites), deletes channels, roles, webhooks and invites they made, removes timeouts, takes
  permission grants back, bans bots they added, and restores the server name and vanity URL. Anything else they do
  in the next two minutes (requests already in flight) is undone straight away and added to the same alert. The
  attacker is punished first and the rebuilding happens after, so they're stopped before the slow part. Long undo
  lists are shortened in the alert ("unbanned a, b, c, d +6 more"). Deleted messages and emojis can't be brought back.

### Changed

- **Shorter help pages.** A category shows 8 commands a page with ◀ `1/6` ▶ next to ← Back, and the aliases of just
  those commands. The commands people use most come first (ban, kick, timeout… in Moderation; play, skip,
  queue… in Music). Commands that describe their own arguments (`addrole <member> <role>`) show them instead
  of `<text> <text>`.
- **`,help` matches the requested layout.** A plain home card ("select a category below to view its commands.",
  `prefix: ,`) with one grey button per category. A category is one page: `` `,play <query>` - play a song or
  playlist. `` for every command, then `Aliases: play → p • queue → q`, `prefix: ,`, and a ← Back button. No page
  buttons: Community was split into Community, Fun and Images so every category fits on one page. Pages are built
  when the menu opens, so a click is one quick edit. `,help <command>` still has the full card.
- **Developer and Secret menus folded into help.** Developers get a **Developer** button in the same menu,
  in the same style, listing every developer command. `,dev`, `,secret` and `,help dev` open it. The old telemetry
  card and the Secret suite (which showed the token's last characters and parts of passwords in the channel) are
  removed; `,system`, `,version` and `,errors` still give live details.
- **Status:** the bot's presence is now only `Protecting X guilds | Y users` (refreshed when it joins or leaves a
  server and every 5 minutes). The rotating lines and the `STATUS` setting are gone; a status saved by an older
  version is cleared once. Developers can still override it with `,setstatus`.
- **`#veil-errors` and `#veil-auth` live under VEIL LOGS**, the same category as the server's log channels (made if
  missing); channels created earlier at the top level are moved in on the next start.

### Security

- **Nothing private is posted where server admins can read it.** Tracebacks, error reasons, `,eval`/`,error`
  output, `,gitpull` and `,version` are scrubbed of bot tokens and every secret from `.env`, GitHub tokens,
  credentials in URLs, GitHub addresses, the repository owner/name and the bot's folder path. `,gitpull`/`,version`
  show short commit IDs only (no repository, account or commit titles). Command log cards for developer commands
  show the command name with "arguments hidden".

### Added

- **`,version` and a self-explaining update.** `,version` shows the commit the bot is running, the one on disk and
  GitHub's `main`, where the folder pulls from, and what to do about a mismatch. The console prints a `[git]` line on
  every start (updated / up to date / sync failed and why), the startup box shows the running commit, and `,gitpull`
  names the repo it pulled from and explains failures (login rejected, GitHub unreachable, wrong repo address, not a
  git checkout) instead of a bare git error.
- **Detailed log cards.** Every log is now a titled card (`Roles Added — Name`) with the person's avatar and labelled
  fields instead of a one-line note. Each one shows who it is about (mention, username and ID), who caused it from
  the audit log (or "Unknown" when Discord doesn't say), and context: account age and join date, role count, the
  full list of roles added or removed with their IDs and a ⚠️ for dangerous permissions (administrator, manage roles,
  kick/ban…), reasons, jump links, channel and role facts (colour, position, topic, slowmode), invite limits and
  usage, who moved where in voice, and the IDs in the footer. One timestamp, shown in each viewer's own time.
- **Command logs redone.** Each card shows who ran it, the full command, the channel with a jump link, the permission
  level and rank that allowed it and who granted it, whether it completed (with how long it took) or failed (with the
  reason), the module and the alias used. Failed commands are logged too. Moderation case cards use the same layout.
- **IDs are set up by the bot.** `OWNER_IDS` is optional now: developers are the owner (or all team members) of the
  bot's Discord application, found at startup, plus any IDs you still list. The dashboard login reads the Client ID
  from the bot itself, so only `DISCORD_CLIENT_SECRET` and `DASHBOARD_URL` are needed. Crash tracebacks and
  unauthorized-server alerts go to private `#veil-errors` / `#veil-auth` channels the bot creates once in a server a
  developer owns or is in (visible only to the bot and developers; made again if deleted). `OWNER_IDS`,
  `ERROR_LOG_CHANNEL`, `AUTH_LOG_CHANNEL` and `DISCORD_CLIENT_ID` still work as overrides.
- **Private mode** (`PRIVATE_MODE`, on by default). Only bot developers, the server owner and members who hold a
  permission level (directly or through a role, or a fakeperms role) can run commands. Everyone else, including
  Discord administrators without a level and anyone in DMs, is ignored without a reply. Set `PRIVATE_MODE=false`
  to open public commands to every member again.

### Removed

- `,invite` (it handed anyone an Administrator invite link).
- Server, user and channel counts from `,botinfo`, and the "guilds" line from the rotating status.

### Changed

- **One reply style for the whole bot.** `ctx.approve`, `warn`, `deny` and `neutral` now send a single coloured line
  as a reply (green worked, amber careful/empty, red failed, grey info) with no author header, footer or timestamp,
  the same look the role commands already had. Every command error is now a red `failed: reason` line;
  only the cooldown nudge stays amber. Missing Discord permissions on ordinary commands keep their rank wording.
  The reply rules are in CONTRIBUTING.md.
- **Developer, music, feed and integration replies redone** in the shared style: `blacklisted 123`, `reloaded 2
  modules`, `set the volume to 80%`, `looping the queue`, `added feed #3 · new YouTube posts from ... go to #videos`,
  `linked Last.fm ...`. Empty developer lists say so (`nothing is kill-switched`, `there are no antinuke presets`).
- The error handler's last-resort messages (not in a server, command disabled, timed out, Discord rejected the
  request, bad input) now use the same red `failed: reason` line as every other error.
- **Utility, permissions, automod and AI replies redone** in the shared style: `turned snipe off for this server`,
  `you're now AFK: lunch`, `added a note for @user`, `set @user's permission level to Admin`, `turned the invites
  filter on`, `blocked spoiler`. Every toggle (link allow-list, blocked words and patterns, filter exemptions,
  uwulock) says which way it went instead of "toggled".
- `permission check` / `up check` answers with a plain grey note (`@user has the Admin permission level`) instead of an
  amber warning; `clearsnipe` replies with a line instead of only a ✅ reaction; `ping` and `uptime` lost their emoji.
- Empty lists say so (`you have no reminders`, `@user has no notes`, `no words or patterns are blocked`, `no messages
  have been counted yet`) and list titles show the total.
- **Server-setup replies redone** (settings, welcome/goodbye/boost, autoroles, starboard, counters, bump, levels,
  VoiceMaster, tickets, giveaways) in the shared style: `set the server prefix to !`, `turned leveling on`,
  `<#chat> no longer gives XP`, `added @Support to the support roles`, `locked your channel`. Toggles say which way
  they went instead of "toggled", and the wording no longer says "Veil" in the welcome preset reply.
- Empty lists say so (`no aliases are set`, `no autoroles are set`, `nobody has any XP yet`, `there are no active
  giveaways`) and list titles show the total.
- Staff-only mode and fake-permission notes are now small subtext lines under the reply.
- **Antinuke, antiraid and anti-alt replies redone.** Short lower-case lines that say what changed:
  `turned antinuke on`, `set the Ban rule to 3 in 60s → ban`, `whitelisted @user`, `made @user an antinuke admin`,
  `mass join filter set to 10 joins in 10s`. Whitelist commands use mentions, warn (amber) when nothing changed,
  and the antiraid/anti-alt whitelist toggles now say whether they added or removed the user.
- Antinuke usage hints (`failed: usage: !an ban <count> <punishment> <timeframe>`) and the preset help follow the
  server's prefix instead of a hard-coded `,`.
- **Moderation replies redone.** Every moderation command answers in the shared style with a mention and the case
  number: `banned @user · case #12`, `timed out @user for 10 minutes · case #13`, `warned @user (warning 3) · case #14`,
  `locked #general`, `purged 12 messages`. Same for kick, softban, unban, jail, quarantine, nicknames, slowmode, the
  role blacklist and `addpermall`/`removepermall` (which no longer build their own embed with a footer).
  Failures read `failed: reason` in lower case. Mass bans and kicks say how long the window was and only mention
  failures when there are some.
- Empty lists now say so (`@user has no warnings`, `this server has no cases yet`, `nobody is jailed`,
  `no roles are blacklisted`) instead of sending nothing, and list titles show the total.
- `purge after` no longer errors when the command message was already deleted.
- **Logging rebuilt around per-category channels.** `,logs setup` creates a private **VEIL LOGS** category with
  `message-logs`, `member-logs`, `role-logs`, `channel-logs`, `voice-logs`, `mod-logs`, `server-logs`,
  `command-logs` and `antinuke-logs`; `,logs` opens a panel to point each category at a channel (or turn it off).
  Subcommands: `set <category|all> #channel`, `off`, `auto` (re-detect by channel name), `test`,
  `ignore add|remove <#channel|@user>` and `cleanup`. `,setuplogs` and `,cleanuplogs` still work.
  The group is now `logs` (alias `log`).
- Log entries (now detailed cards, see Added above): who did it (looked up in the audit log) and a footer with the user/message IDs. Edits, deletes, joins, leaves,
  role and nickname changes, channel/role/emoji/server changes, voice moves, bans/unbans, kicks, timeouts and
  command usage each get their own card. Bulk deletes, invites and emoji changes are now logged as well.
- Kicks and timeouts are logged to the **Moderation** channel alongside bans. Moderation case cards use the same style.
- The antinuke alert card honours the channel chosen under `,logs` (Antinuke) before falling back to its own `log` setting.
- The **Unban** button on ban cards is now persistent: it keeps working after a bot restart.
- The bot no longer creates log channels by itself when it joins a server; run `,logs setup` instead.
- **`,help` rebuilt.** The home card is the short "Select a category below to view its commands." prompt with one
  plain button per category you may open (Secret stays red); numbered lists, 10 per page, with ◀ ▶ and a page
  counter; 🏠 Home and 🗑 close. `,help <command>`
  now shows a card with syntax, a generated example (commands can set `extras={"example": ...}`), aliases,
  and the rank/permissions needed. A mistyped command suggests close matches you are allowed to see.
- The developer menus (Developer overview, Secret Suite) moved out of `core/help.py` into `core/devmenu.py`.
- Subcommands such as `role add` are filed under the same category as their group, so the rank needed to see
  them in help matches where they are listed.

### Security

- **Web dashboard locked down.** It previously started on every boot, listened on all interfaces and had no
  login, so anyone who found the port could list every server and add themselves as an antinuke admin.
  It is now off unless `DASHBOARD_ENABLED=true`, listens only on `127.0.0.1` unless Discord login is configured,
  signs people in with Discord and only lets server owners (and `OWNER_IDS`) edit a server. Forms carry CSRF
  tokens, cross-site POSTs are refused, and server names are HTML-escaped.

### Added

- **Log setup in every server, automatically.** On every start, and whenever the bot joins a server, it runs the
  log setup in each server it's allowed in and can manage channels in (one at a time, a short pause between
  servers). `,logs setup on` / `,logs setup off` (developers) switch this for every server; it is on by default.
  `,logs setup` still sets up just the current server.
- **VEIL LOGS sits at the top** of the channel list (above every other category).

### Fixed

- **"The application didn't respond in time".** Clicking a menu that had expired (timed out, or from before a
  restart) got no answer. Now the bot takes its dead buttons off and says privately that it expired, and any click
  whose handler hasn't answered in 2.5 seconds is acknowledged before Discord gives up. `,help` stays open for
  5 minutes instead of 3.
- **Editing a message no longer runs a command.** It used to re-run an edited message as a command, so a message
  could be turned into a different command afterwards.
- **Antinuke false alarms.** The Role Invite rule fired on every invite an ordinary member made (1 in 60s), so the
  owner and developers got an alert for normal invites. It is now **Invite Spam** (10 invites in 60s, which also
  deletes them), and saved settings still on the old instant rule are moved over once. Other bots creating channels,
  roles, webhooks or invites as part of their job (ticket, logging and role bots) no longer count; bots deleting or
  banning still do. Renaming the server isn't treated as an attack; changing the vanity URL still is.
- **`[revert]` in `,an` was mostly untrue.** It now shows on exactly the rules whose damage is undone.
- **Command log cards were cluttered.** The user ID wrapped across lines next to the avatar thumbnail and the
  permission read "rank 10000 · granted by Built-in". The card now shows the person in the author line (no
  thumbnail), the command as the card's text, one short line per field (User, Channel · jump, Permission with the
  role that gave it, Result with the time, Module) and the IDs once, in the footer.
- **Secret help: the "Tokens & Secrets" / "Secret Commands" button failed** ("This interaction failed"): it read its
  view after rebuilding it, which detaches the button.
- **Help lists wrapped onto two lines.** Each entry now fits on one line: the description's first clause without
  asides or examples (those stay on `help <command>`), only the two shortest aliases, no "+N" alias count and no
  subcommand count on list pages. Every help button was clicked through in a test harness (375 as a developer, 61 as
  a member) with no errors.
- **`,logs setup` missed the old catch-all channel.** `#veil-utilities-logging` is now filed under VEIL LOGS too once
  it stops receiving logs (still never deleted).
- **`,logs setup` didn't move or update anything** when the server already had log channels ("Everything was
  already set up"). It now gives every category its own channel when several share the old catch-all
  `#veil-utilities-logging` (the dedicated ones like `#bans` or `#command-logs` are kept), moves every log channel
  into VEIL LOGS (permissions untouched; channels like `#general` or `#roles` are never moved), lists channels that no
  longer get logs instead of deleting them, and also files `#veil-errors`/`#veil-auth` there. A channel named
  `join-logs` now wins over the member-log fallback for joins and leaves.
- **Help pages broke their own formatting.** A description cut short inside `code` (e.g. `bump`) left a backtick
  open, so the rest of the page rendered as code with raw `**` showing. Descriptions are now shortened at a word
  and never leave code, bold, spoilers or brackets open.
- **Bad member arguments said `could not convert "user" into Member or User`.** The reply and the command log
  now say what was typed: `couldn't find a member or user matching $`, without exception class names.
- **Hosts could keep running old code without saying so.** The start-up sync swallowed every failure, gave up when
  any file had been edited by hand, and reset to `origin/main`, which a checkout cloned for another branch never
  refreshes. It now resets to the commit it just fetched, saves hand edits to `local-edits-*.patch` and carries on,
  says what happened, and restarts itself once if `main.py` changed in the pull. `,gitpull` also applies files that
  are newer than the running bot even when the folder is already up to date.
- Dashboard home page crashed with a `KeyError` (unescaped CSS braces in a `.format()` template).
- Dashboard antinuke punishment was saved as `action`, which the antinuke never reads; it now sets `punishment`.
- Dashboard log channels were saved under `logging.channels`, which nothing reads; they now go to `logs`.
- Opening a server in the dashboard could cache an antinuke config without defaults, making the antinuke
  fail for that server until restart.
- The dashboard started again on every gateway reconnect; it now starts once in `setup_hook`.

### Added

- **Veil Utilities Help Redesign** — Redesigned `,help` menu matching the elite Veil Utilities style:
  - Blurple home overview (`0x5865F2`) with clean 2-row category grid (no secret or developer clutter).
  - Mint-accented category cards (`0x57F287`) with signatures (`,cmd [args] - desc`), aliases block, and dedicated `[Back]` navigation button.
  - Developer and Secret commands hidden from regular members.
- **Server Staff-Only Mode (`staffonly` / `botlock`)** — Global server setting allowing owners to restrict the bot so regular members cannot run commands.
- **Designated Bot Channels (`botchannels` / `botchannel`)** — Whitelist specific channels (e.g. `#bot-commands`) where non-staff are permitted to run commands.
- **Staff Notes System (`notes`)** — Dedicated staff notes for members (`,notes <member>`, `,notes add`, `,notes clear`).
- **Permission Levels Redesign** — Compact, single-card embed for `,permlevels` replacing oversized multiple fields, added `,perm` alias so `,perm add <member> <level>` works directly, and added staff protection.
- **Interactive Snipe Pagination** — Added `[◀ Prev]` and `[Next ▶]` button controls to cycle through recently deleted messages.
- **Veil Utilities Channel Logging** — Auto-detects and formats event logging for dedicated channels:
  - `#command-logs`: Logs every executed command with user, code-block command, channel, permission level, and granted-by attribution.
  - `#join-logs`: Formats Member Joined (account age, creation date, invite used) and Member Left (roles had).
  - `#bans`: Formats bans and unbans with persistent, interactive `[Unban]` (green) and `[Reban]` (red) buttons.
  - `#veil-utilities-logging`: Auto-detected channel for general server, role, channel, and message updates.
- **Dynamic Presence Activity** — Custom status dynamically displaying `Guarding {users:,} users across {guilds} guilds • Watching over the community` matching Veil's profile presence.
- **Lavalink Connection Cleanup** — Cleanly close wavelink node sessions and pool connections on shutdown/unload, fixing `Unclosed client session` and `Unclosed connector` asyncio warnings.
- `tests/test_veil_redesign.py` — expanded to 10 unit tests (168 tests total).

### Fixed

- **Music Playback Hijacking** — Listeners can no longer stop playback, clear the queue, or change volume when no DJ role is set; controls now require staff permissions, DJ role, or being alone in VC with the bot.
- **Poll Command Unrestricted** — Added `manage_messages` permission requirement to `,poll` so normal members cannot spam polls.
- **Home button on the help menu** — one tap back to the category overview instead of
  re-clicking the active category.
- **Replies**: every bot response now threads the invoking message as a Discord reply
  (without pinging), with a plain-message fallback if the original was deleted.
- `tests/test_menu_reply.py` — Home-button and reply-threading coverage.
- `tests/test_hierarchy.py` — moderation protections (self / server owner / bot developer /
  role hierarchy) and panel-safe restart coverage.

### Fixed

- **`,restart` never came back online on container hosts** — `os.execv` replaces the process
  the panel tracks and the restart died silently. Restart now flaps the process with a
  non-zero exit code, which Pterodactyl-style panels detect as a crash and auto-restart
  within seconds.

### Security

- **Bot developers are protected from moderation** — `check_hierarchy` (ban, softban, kick,
  timeout, jail, forcenickname…) and the warn-management guard now refuse to target a bot
  developer, on top of the existing self/server-owner/role-hierarchy checks.

## [1.1.0] - 2026-10-24

### Changed

- Console logging redesigned: short timestamps, aligned colored levels, tidy logger names,
  and a versioned startup banner. discord.py/wavelink chatter is silenced — the bot's own
  logs say the same things once, properly formatted. Plain format is kept for the log file;
  `LOG_COLOR=0` disables color.

### Security

- Hidden commands are now developer-only at the **global check level**: for anyone else they
  behave as if they don't exist (silent `CommandNotFound`) — guessing a dev command's name
  reveals nothing. Previously they relied on per-cog checks only.
- DevTools cog failures are silent too, consistent with the other developer cogs.

### Added

- **8 new image filters**: `glitch`, `sketch`, `solarize`, `rainbow`, `vignette`, `censor`,
  `oilify`, plus `duotone` (veil-brand pink-on-dark). `chaos` can now stack the new ones.
  GIFs stay animated through all of them.
- **AI model failover**: every provider now prefers a ranked list of up-to-3 models (13 models
  across Groq, Gemini, OpenRouter and OpenAI) and a request silently walks to the next model
  when one is retired, rate-limited or slow. `ask provider` still shows the live pick.
- `tests/test_filters_ai.py` — render checks for the new filters (incl. animated GIFs) and
  model-rotation behavior against a fake provider.

### Fixed (continued)

- `giveaway reroll` now confirms with a link to the giveaway channel and warns when no valid
  entries remain, instead of silently doing nothing.

### Added (lockdown suite)

- `tests/test_lockdown.py` — 12 tests covering the hidden-command gate, help-menu lookups
  (commands and groups), proof that no permission level can unlock developer tools, static
  checks that dev cogs always require bot-owner, a full sweep proving all 36 hidden commands
  are refused for strangers, and that crash replies never echo exception messages.

### Security (follow-up)

- `,help <hidden group>` no longer shows dev group descriptions to non-developers —
  it pretends the command doesn't exist, exactly like single commands already did.
  Help-menu hidden gating now also walks parent chains.
- Verified: permission levels (helper/mod/admin/overseer…) can never unlock developer
  commands — those check bot-owner identity (`OWNER_IDS`) and nothing else; no command can
  modify `OWNER_IDS`. Startup config logging masks all secrets; crash responses show only the
  error type + ID.

### Fixed

- Automod: partial-word entries (ending in `*`) no longer also run a literal-star regex
  (`a and b or c` operator-precedence bug).
- Automod: spam tracker no longer accumulates one dict entry per (guild, user) forever.
- Automod: filter values are range-checked (caps 30-100%, mentions 3-50, timeout max 28 days…);
  capped at 100 blocked words and 20 regex patterns.

## [1.0.0] - 2026-10-24

First stable release. 386 commands across 22 modules.

### Added

- **Zero-setup AI** — `AI_API_KEY` auto-detects Groq, Gemini, OpenRouter and OpenAI keys and
  picks the provider and free model automatically. With no key at all, `ask`/`summarize` fall back
  to a free no-signup provider, and `ocr` uses the shared OCR.space demo key.
- **Zero-setup music** — five free public Lavalink 4.2+ nodes with health checks, a connection
  watchdog and automatic failover. Set `LAVALINK_URI` to bring your own, or `MUSIC_ENABLED=false`
  to turn music off.
- **Spotify fallback** — `,sp` search works with no Spotify app via Deezer data.
- Full bug audit across every module: giveaway validation, ticket dedupe, reminder caps
  (25 per user), level XP caps, VoiceMaster bitrate limits, loop isolation so one failing
  background task can't take others down.

### Fixed

- Bot-only destructive actions (timeouts, unbans) are now counted by antinuke.
- Startup no longer depends on python-dotenv and gives a clear missing-package message.
- Run from any directory — the database and log paths no longer depend on the working directory.
- Feeds survive per-post failures instead of dying on the first bad item.

### Security

- SSRF-safe HTTP helper (`core/net.py`) blocks private and link-local addresses for every
  user-supplied URL; DNS rebinding is caught via a resolver trace hook.
- Downloads are size-capped (`read_capped`) everywhere media is fetched.
- Fake permissions can no longer be granted to `@everyone`, and `uperm` ranks are enforced.

## [0.1.0] - 2026-09-01

Initial public version: antinuke, antiraid, moderation, automod, VoiceMaster, permission levels,
levels, giveaways, tickets, feeds, AI, imaging and music.

[1.0.0]: https://github.com/aidendixon602-png/veil-utilities/releases/tag/v1.0.0
