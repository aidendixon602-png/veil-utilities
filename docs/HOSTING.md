# Hosting and updating Veil Utilities

[README](../README.md) · [Configuration](CONFIGURATION.md) · [Operations](OPERATIONS.md) · [Antinuke](ANTINUKE.md)

## Deployment checklist

1. Prepare a Discord bot in the [Developer Portal](https://discord.com/developers/applications). Enable Message Content for prefix commands; enable Server Members and Presence if the features you use need them. Invite it with the permissions and role position needed for those features.
2. Choose a host with a supported Python version, internet access to Discord and any chosen integrations, and **persistent, writable storage**. CI is configured for Python 3.10–3.13; the project declares Python 3.10 or newer. Resource use depends on server size and enabled features.
3. Clone or upload this repository so `main.py`, `requirements.txt`, `core/`, `cogs/` and `assets/` are together. Create a virtual environment and install `requirements.txt`. Copy `.env.example` to `.env`, set the token and review [configuration](CONFIGURATION.md), especially `OWNER_IDS`, authorization and private mode.
4. Persist `DB_PATH`, its SQLite sidecars and backups outside ephemeral containers, or configure PostgreSQL with its own backups. Protect `.env`, database URLs, logs and backups.
5. Set the **process environment** variable `AUTO_SYNC_GIT=0` if you want a controlled deployment. Start with `python main.py` in the project directory and use a process manager or hosting panel to restart on failure.
6. Check startup logs, run `,help` in an authorized server and verify intended permissions. Test security rules and restoration in a disposable server, not production.

### Panel hosts, including Wispbyte

Panel interfaces differ. Choose a Python application, set the entry point to `main.py`, and configure the panel to install `requirements.txt` or run a startup command that does so. For a checkout already located in `/home/container`, a possible Linux command is:

```bash
cd /home/container && python -m venv .venv && .venv/bin/python -m pip install --disable-pip-version-check --quiet -r requirements.txt && AUTO_SYNC_GIT=0 exec .venv/bin/python main.py
```

A single `--quiet` suppresses pip's routine package lists and `Requirement already satisfied` lines, not
warnings or errors; `--disable-pip-version-check` removes the pip upgrade notice. The `&&` chain still prevents
starting the bot if installation fails. Remove `--quiet` temporarily when diagnosing an installation failure.
These lines occur before `main.py` starts, so Veil's `LOG_LEVEL` cannot control them. On Python 3.12, skipping
`audioop-lts` because its Python-version marker does not match is normal; it is required on Python 3.13 and newer.
Do not redirect installation errors to `/dev/null` just to clean up the console.

If your panel installs dependencies in a separate build/install step, routine starts can instead use
`cd /home/container && AUTO_SYNC_GIT=0 exec .venv/bin/python main.py`. Install `requirements.txt` first and again
after dependency, Python-version or virtual-environment changes. Do not run either command alongside an existing bot.

Adjust the path and startup syntax to your host. A first installation needs package-index access. Panel storage and restart policies vary; verify that `.env`, the database and backups persist across rebuilds. For uploads, use a current repository archive rather than relying on an assumed prebuilt ZIP name. See [troubleshooting](OPERATIONS.md#troubleshooting) if imports or startup fail.

#### Blank panel console

A running container or panel uptime does not by itself show that Python or the bot is running. Check the
panel's startup configuration: it must launch the Python application and the actual `main.py` from this
repository. If the panel accepts a full command and dependencies are already installed, one option is
`AUTO_SYNC_GIT=0 python -u main.py` from the project directory; other panels require the entry point and
environment variables in separate fields. Check the panel environment as well as `.env`: process values
win over file values. Do not start a second instance alongside a running bot.

After a controlled restart, Veil configures UTF-8, line-buffered stdout/stderr and logs `Starting Veil Utilities`
before checking dependencies. Bootstrap dependency/configuration failures are flushed to stdout too. Application
logs use `YYYY-MM-DD HH:MM:SSZ | LEVEL | logger | message` (UTC) on stdout and in `LOG_FILE` (default `veil.log`,
5 MB with three backups). Pre-configuration bootstrap lines are console-only. A panel's `Server marked as running`
message describes the container, not Discord login. Python-level failures before logging initializes, native SDK
output and the hosting panel's own messages are outside Veil's formatter.

### Console output

- Startup uses untruncated log rows instead of a fixed-width box. It reports the account, runtime, shards, guild
  member-count sum (not unique users), commands, database and optional dashboard. Security is reported as a loaded
  module, not a claim that every server's protections are enabled or have sufficient permissions. Server owners
  should check `,antinuke health` in each server.
- The database row reports whether the real SQLite connection or PostgreSQL pool finished initialization and is
  still owned/open in the adapter. It is not a continuous SQL health check; `,ping` performs a bounded live probe.
  Failed or cancelled initialization is not reported as connected, and a successful close clears the status.
- A successful command is `INFO`; expected rejections are `WARNING`; unexpected command exceptions are `ERROR`.
  Summaries contain command names, numeric user/server IDs, duration when available and a failure class, **not
  arguments, message content or raw exception messages**. Private Discord error handling remains separate.
- Normal idle operation is quiet. `CONSOLE_HEARTBEAT=false` is the default; set it to `true` only if you want one
  `INFO` status line every five minutes. This setting does **not** disable Discord's actual network heartbeat,
  presence updates or background tasks. `LOG_LEVEL=WARNING` also suppresses optional `INFO` status lines.
- Shard connection, disconnection and resume events are logged when they occur. A full startup summary appears
  only once per bot instance, not on every `on_ready` event. Transient login retries retain their backoff without
  countdown spam; unexpected fatal main-loop errors now exit nonzero for a host's failure policy.
- `LOG_COLOR=auto` uses plain text on non-TTY panels such as Wispbyte. Use `LOG_COLOR=1` if the panel supports ANSI
  colors, or `LOG_COLOR=0` / `NO_COLOR` to disable colors. There are no animations or cursor-clearing sequences.
- Known configured secrets, tokens, webhook credentials and URL credentials are scrubbed from both handler outputs,
  including exception/stack traces. Embedded control characters are escaped and continuation lines are indented.
  Redaction is best-effort: logs still include operational metadata and may contain unknown sensitive values. Do
  not publish logs or share `.env`. Rotate any real credential that has already been disclosed.

An empty console while the bot is idle is now expected. Panel log retention varies; if you need the startup
sequence, open the console and perform one controlled panel restart, or inspect `veil.log` in the file manager.
If no `Starting Veil Utilities` line appears after **Restart**, verify **Configuration → Startup / Entry File**
points to `main.py`. Do not start a second bot or delete `.env`/databases while troubleshooting. The latest
[console and targeted repository audit](CONSOLE_AUDIT.md) records the scope, fixes and outstanding risks.

## Updating

Back up the database and `.env` before an update and review the [changelog](../CHANGELOG.md), [production audit](PRODUCTION_AUDIT.md) and release notes. Test the update on a non-production copy where practical. A typical clean checkout of `main` can be updated manually:

```bash
git status
git pull --ff-only origin main
python -m pip install -r requirements.txt
AUTO_SYNC_GIT=0 python main.py
```

Run the last command under your process manager rather than starting a second bot instance. Do not use this procedure to overwrite local changes; inspect `git status` and resolve them first. A fast-forward pull fails rather than rewriting a divergent checkout.

**Important:** Unless `AUTO_SYNC_GIT=0` is configured, `main.py` fetches `origin/main` and performs `git reset --hard` to the fetched commit at startup. Current code loads `.env` **before** this step; the host's process environment still wins. The reset may discard local commits or tracked changes. A patch of tracked edits may be written, but it is not a complete backup. The developer `,gitpull` command also uses a hard reset. Explicit deployment and backups are safer than relying on the startup sync. Older audit snapshots describe a different dotenv ordering; follow this guide and verify the startup log.

PostgreSQL upgrades may alter tables and take locks; test and back up first. Changing `DB_PATH` or `DATABASE_URL` does not migrate data. Details and restore cautions are in [database operations](OPERATIONS.md#database-and-backups).

## Dashboard

The dashboard runs in the bot process and stays **off by default**. It requires Discord OAuth and HTTPS. **Only Veil bot developers can access the dashboard**; server owners, administrators, staff and users with Veil levels have no access unless independently recognized as developers. Discord bot command permissions are unchanged. Configured `OWNER_IDS` and Veil's built-in developer IDs are authoritative until configuration changes; Discord application owners and accepted team members are checked against fresh application information on each request. An API error denies access. Developers can access joined servers and manage the authorization list. Review these access changes with operators before deploying; do not deploy without authorization.

Signed sessions last at most 12 hours and are also registered in process memory. Logout revokes the current session, and a process restart invalidates all dashboard sessions, even with the same signing secret. This is not a shared session store: use one bot/dashboard process, and do not assume logout revokes a token held by another process. Login and request limiting are process-local and use the actual TCP peer, not forwarded headers; behind one proxy anonymous visitors share a rate bucket (60/minute), while signed-in users share a per-user bucket (240/minute). Configure upstream rate limiting too. Dashboard request logs include numeric user ID, method and status but not URLs, OAuth codes, cookies, form contents or credentials. Protect and retain logs appropriately.

1. Choose a public HTTPS origin and a hosting provider or reverse proxy that can route it to the bot's backend port. The backend must bind to loopback (default `127.0.0.1:8080`) and the HTTPS reverse proxy or tunnel must run on the same host/network namespace. Non-loopback binds are refused. Do not publish the unencrypted backend directly.
2. In the Discord Developer Portal for the **same application as the bot**, add the exact redirect `<DASHBOARD_URL>/callback` to OAuth2. For example, `https://veil.example.com/callback`. The public address is an origin, without a path or query.
3. In the host's private environment, set `DISCORD_CLIENT_SECRET`, `DASHBOARD_URL`, and a random `DASHBOARD_SECRET` of at least 32 characters. The OAuth client ID is detected from the bot unless `DISCORD_CLIENT_ID` is explicitly set. Never share these secrets or put them in Git.
4. Once the proxy and OAuth redirect are ready, set `DASHBOARD_ENABLED=true` and restart the bot. Open your configured HTTPS origin and sign in with Discord. Missing login settings or a non-HTTPS URL are rejected. If the host cannot expose an HTTPS website, keep the dashboard disabled.
5. Test access using a bot developer, a server owner, an Administrator and an unrelated account; confirm the non-developer owner, administrator and unrelated account are denied on both pages and direct APIs. Test changes on a disposable server first. Verify server authorization and any requested leave independently in Discord.

### Using ngrok on the bot host

If the host cannot provide HTTPS, the optional ngrok SDK can connect a public HTTPS domain to the bot's **loopback** listener without a separate startup command. Use your account's ngrok-assigned domain as `DASHBOARD_URL` (a public HTTPS origin with no port), register its `/callback` redirect in Discord, and privately set `NGROK_AUTHTOKEN` and `DASHBOARD_NGROK_ENABLED=true`. Install the current `requirements.txt`, set `DASHBOARD_ENABLED=true` after OAuth is configured, and restart. Keep `DASHBOARD_HOST` unset or `127.0.0.1`; do not forward its port publicly. The tunnel will be stopped on shutdown. If it cannot connect, Veil attempts to stop the dashboard listener and the bot continues; cleanup failures are reported and retried at shutdown. Inspect the host's network access and ngrok account settings. `session connection: no ngrok error code returned` establishes a failed SDK connection, **not** whether the token, network, quota or account is the cause. Do not rotate working Discord OAuth credentials just because ngrok cannot connect. A backend-listening message is not proof of a working tunnel; a connected tunnel is not proof of a successful OAuth login. The integration requires outbound access to ngrok and its SDK; compatibility with a particular hosting plan must be tested.

The ngrok HTTPS endpoint is public; the random-looking address is not access control. Veil's Discord login still enforces access. HTTPS terminates at ngrok, which can process dashboard traffic; review your ngrok traffic inspection, retention, and account access settings, and avoid exposing OAuth codes or cookies. The free plan can have quotas and interstitials. Keep your ngrok token private and do not put it in a startup command, Git or screenshots.

### Troubleshooting Discord login on Wispbyte or another panel host

The bot, dashboard listener and log file run **on the hosting server**, not on the PC you use to open the panel.
A request to `http://127.0.0.1:8080` from your PC tests your PC, not Wispbyte. Use the configured public HTTPS
address in your browser. Read `LOG_FILE` (default `veil.log`, next to `main.py`) in the host's file manager or
watch the panel console while attempting a fresh login. Do not start a second bot locally to diagnose the hosted instance.

The browser-to-bot ngrok tunnel and the bot-to-Discord OAuth requests are separate connections. A working
ngrok page does not prove that the bot host can reach Discord's token or identity endpoints. OAuth now uses
the live bot's Discord connection pool (preserving its selected IPv4/IPv6 route) with a separate, cookie-free
HTTP session, and honors `DISCORD_PROXY` (then `HTTPS_PROXY`, then `HTTP_PROXY`) for **both** requests.
Do not use a random public proxy or expose the unencrypted dashboard port to work around a login failure.

The login page and console report a safe stage (`token` or `identity`), reason and HTTP status when available.
For example: `Dashboard login failed (stage=token; reason=credentials; HTTP 401; invalid_client)`.
Only known OAuth error codes are included; Discord response bodies/descriptions, exception messages, tokens,
client secrets, cookies and one-time login codes are never included in these diagnostics.

| Reason | What to check on the bot host |
| --- | --- |
| `credentials` / `configuration` | Use the **OAuth2 Client Secret**, not the bot token or `DASHBOARD_SECRET`, from the same Discord application as the bot. Remove an unintended `DISCORD_CLIENT_ID` override. Verify the exact `<DASHBOARD_URL>/callback` redirect in that application. Restart after changing settings. |
| `invalid_grant` | Start a **new** login with the retry button, not by refreshing or reusing a callback URL. If repeated, verify the client ID and exact callback redirect. An expired/used code is not proof that the client secret is wrong. |
| `rate_limited` (HTTP 429) | Wait before retrying. Shared hosting IPs may share Discord limits; ask the host about its Discord connectivity or privately configure a trusted proxy. Changing OAuth secrets does not fix a rate limit. |
| `blocked` (HTTP 403) | Check the host's Discord connectivity, hosting-IP/proxy restrictions and the application's OAuth2 settings. |
| `connection` / `timeout` / `proxy` / `tls` | Check the host's DNS, outbound HTTPS, proxy configuration, clock and CA certificates as applicable. Do not disable TLS verification. |
| `unavailable` / `identity_rejected` / `invalid_response` | Start a fresh login after a short wait. If repeated, inspect the safe stage/status and check the host's Discord connection or proxy. |

A failure clears the old OAuth state cookie and offers **Try Discord login again**; each retry creates a new
state and authorization code. The token exchange is not automatically retried because its code is single-use.
If changing `.env` appears to do nothing, check whether the hosting panel supplies an older process environment
value (which takes precedence over `.env`), then restart the hosted bot. Share only the safe diagnostic line,
not the full callback URL, `.env`, Discord secret or proxy URL. Genuine invalid credentials or a host-side
network block still require correcting that external configuration; the bot cannot regenerate credentials or
change the hosting provider's network policy.

Bot developers can manage Administrator-role grant authorizations through the dashboard for individual
members and roles under **Antinuke → Administrator-role granters**. Enter a Discord ID and select its type;
authorizing a role covers all current and future human holders and requires acknowledging that scope. This
does not grant Antinuke whitelist status. A signed revision prevents stale dashboard edits from overwriting
newer Discord-command changes within one bot process. See [Antinuke](ANTINUKE.md#scoped-administrator-role-grants)
for the per-person cooldown, eligibility, and the narrow Permission Grant exception.

The dashboard covers server overview, the server command prefix, command-access restrictions, disabled commands, explicit server authorization for developers, logging routing and exclusions, and selected role-blacklist, automod, leveling, ticket and antinuke settings; it is not a replacement for every bot command. The developer overview links to **Server Management**, which shows searchable server cards and filters. Developers see all joined servers and an authorization shortcut. The overview has a short setup guide linking to real readiness, logging and Automod controls. Select a server to open its workspace, then use the feature cards or navigation to open individual controls. Developers can use **Server settings** through the dashboard to toggle staff-only mode, set comma-separated command-channel IDs, and disable or enable individual commands. Staff can bypass the channel and staff-only restrictions; server owners and developers bypass disabled commands. An empty channel list permits all channels, subject to other command checks. Each of these forms saves separately and rejects a stale settings snapshot. Developers can use the combined logging and security form through the dashboard; automod, leveling, tickets and antinuke rules have separate save forms. New security roles and users are verified against the server, and changes to security identities require confirmation. The Antinuke readiness panel is a snapshot, not a guarantee; permissions, hierarchy, channel access and Discord availability can change. Logging destination previews use saved configuration and currently visible channels; event-specific fallbacks, exclusions and send permissions can affect delivery. Advanced Automod list entries and exemptions save individually, and removals require confirmation. Automod can delete messages or time members out. Ticket support roles can see private tickets. Turning antinuke off requires confirmation; changing an individual rule does not turn on overall protection. Trusted users and roles are exempt from antinuke enforcement, and trusted bots are also exempt from bot-add detection and quarantine: only add identities you trust. Logging exclusions apply to events that supply a user or source channel. Feature and combined forms reject stale signed snapshots. Dashboard saves are serialized per process; the combined form writes its configuration modules in one SQL statement and only then updates the cache. They are not cross-process compare-and-swap operations: concurrent Discord-command or external writers can still race and overwrite changes. A database communication failure may leave the outcome uncertain; refresh and verify before retrying. Forms show validation errors and success messages; when JavaScript is available, changed forms also show an unsaved indicator and warn before leaving. GET `/api/guilds/{id}/config` supplies a signed `revision` required by the combined POST, in addition to the session CSRF token. The dashboard does not provide host console access. See [dashboard settings](CONFIGURATION.md#optional-dashboard) and [`core/dashboard.py`](../core/dashboard.py) before exposing it.

## Rollback

Stop the bot, restore a verified database backup on a separate copy first, and deploy the intended code revision using your normal release process. Do not run a previous version against a newer schema without testing compatibility. Coordinate restoration of SQLite WAL sidecars or use the PostgreSQL provider's restore procedure. The project's startup sync must be disabled in the process environment when intentionally running an older revision.

The compact `,an` / `,an status` card shows the original 12 rules in a flat list, actual whitelist mentions and command hints, without buttons; any enabled additional rules are shown too. The interactive editor remains at `,an panel`: five additional protections can be inspected or edited under **Advanced**, their enabled state is shown separately, and none enforce while Antinuke is globally off. The dashboard also places additional rule controls in its Advanced section. Existing settings, presets, access checks and enforcement are unchanged. Update the hosted files and restart once to load the new renderer; `AUTO_SYNC_GIT=0` does not download updates automatically.
