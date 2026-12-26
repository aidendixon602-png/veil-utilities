# Roblox integration

[README](../README.md) · [Command reference](COMMANDS.md) · [Permissions](PERMISSIONS.md) · [Developer control center](DEVELOPER_CONTROL_CENTER.md)

Veil's Roblox commands look up **public, read-only** Roblox data and let members link their own Roblox
account. No API key, `.ROBLOSECURITY` cookie, password or Open Cloud credential is needed or requested,
and no command changes anything on Roblox.

Group member **role changes** are a separate, developer-only dashboard feature that uses a configured
Open Cloud key. See [developer control center](DEVELOPER_CONTROL_CENTER.md#roblox-member-role-controls)
and [Rank locks and the 1-second blacklisted-role sweep](#rank-locks-and-the-1-second-blacklisted-role-sweep)
below for automatic enforcement. Neither path is part of the public read-only `.roblox` commands.

## Commands

The full, generated list is in the [command reference](COMMANDS.md#-roblox). Summary:

| Area | Commands |
| --- | --- |
| Profiles | `.roblox [username]`, `.roblox id <id>`, `.roblox search <query>`, `.roblox avatar [username]`, `.roblox history [username]` |
| People | `.roblox friends [username]`, `.roblox groups [username]`, `.roblox creations [username]`, `.roblox badges [username]` |
| Groups | `.roblox group [id]`, `.roblox roles [id]`, `.roblox rank <username> [id]`, `.roblox setgroup [id]` |
| Games and catalog | `.roblox game <place/universe id>`, `.roblox item <asset id>` |
| Account links | `.roblox link <username>`, `.roblox verify`, `.roblox unlink`, `.roblox whois [member]` |

Aliases: `.rblx` and `.rbx` for the group; `.roblox g`, `.roblox av`, `.roblox asset`, `.roblox experience`
and others are listed in the reference.

Most lookups accept a username, a numeric ID, or a `roblox.com` link, and default to the caller's linked
account when the name is omitted. Game lookups accept either the place ID from a
`roblox.com/games/<id>/…` link or a universe ID; Veil resolves a place ID to its universe automatically.

## Permissions

- Lookups require the **Helper** Veil level (`uperm: helper`), matching the other integration lookups.
  The server owner and bot developers bypass this.
- `.roblox setgroup` requires **Manage Server** and sets this server's default group.
- Linking commands (`.roblox link`, `.roblox verify`, `.roblox unlink`, `.roblox whois`) are **not** staff
  commands: anyone may link their own account. `.roblox whois` only shows what a member chose to link.
- All the usual global checks still apply: server authorization, private mode, staff-only mode, bot
  channels, disabled commands, role restrictions and cooldowns. `.disablecommand roblox` disables the
  whole group for everyone except the owner and developers.

## Account linking

Linking proves ownership without any secret:

1. `.roblox link <username>` — Veil resolves the username and stores a **pending, unverified** link with
   a random code such as `veil-1a2b3c4d`. The code is sent by **DM** to the member, not posted in the channel. If
   DMs are closed, Veil asks the member to open them and run the command again.
2. The member pastes that code anywhere in their own Roblox profile description (the About section).
3. `.roblox verify` — Veil reads the profile text through Roblox Open Cloud (`ROBLOX_OPEN_CLOUD_API_KEY` on the
   host; it must be set for verification to work), fresh on every run, and if the code is present marks the
   link verified and **clears the stored code**. The member can then remove the code from their profile.

A pending code expires after 15 minutes; run `.roblox link` again to get a fresh one. `.roblox unlink`
deletes the row. Until verified, `.roblox whois` shows the link as **not verified yet** — an unverified
link is a claim, not proof, so do not use it as an authorization signal.

Links are stored in the `roblox_links` table (`user_id`, `roblox_id`, `username`, `verified`, `code`,
`created_at`) in the same SQLite or PostgreSQL database as everything else. Only the Discord user ID,
public Roblox ID and username, the verification flag and the short-lived code are stored.

Veil does **not** grant Discord roles from Roblox group rank, and does not sync membership. `.roblox rank`
only displays a rank.

## Rank locks and the 1-second blacklisted-role sweep

`cogs/ranklock.py` runs a 1-second loop over authorized servers. Two independent checks are performed:

- **Blacklisted Discord roles:** the loop scans cached members for roles in the server's `roleblacklist`
  and removes unauthorized ones, honoring `.rbl auth` exceptions, authorized roles/people, bot hierarchy
  and Manage Roles permission. The server owner can turn this sweep off with `.blacklistsweep off`.
  Every removal is logged to the Roles log route. Event-driven removal on role assignment and member join
  remains in place.
- **Roblox rank locks (opt-in):** the server owner runs `.ranklock setup <group_id> <role_id> [@role...]`
  to name the Roblox group, the locked role and any extra Discord roles to strip. `.ranklock add @member`
  records a lock for a member with a **verified** Roblox link (`roblox_links.verified=1`) and the rank
  of that locked role. Each tick reads the linked account's public group rank (`core/roblox.py`, cached
  60 seconds); if they were ranked back above the locked rank, Veil logs the enforcement and strips the
  configured Discord roles plus any unauthorized blacklisted roles. If a group-scoped Open Cloud key is
  configured for that exact group (`ROBLOX_OPEN_CLOUD_API_KEY` / `ROBLOX_OPEN_CLOUD_GROUP_ID`), Veil
  also assigns the locked role through the journaled Open Cloud helper in
  `core/dashboard_roblox_roles.py`. Otherwise it only acts in Discord; `.ranklock demote on|off` controls
  this. A failed or uncertain Open Cloud outcome is recorded in `roblox_role_actions` and backed off for
  60 seconds, never retried blindly.

Use `.ranklock on|off`, `.ranklock status`, `.ranklock list`, `.ranklock remove @member` and
`.blacklistsweep [on|off]` to manage the feature. Leaving a server clears its rank locks. Rank checks
depend on public Roblox availability and rate limits; role removals depend on Discord permissions and
hierarchy, so enforcement is best effort rather than a guarantee.

## Server default group

`.roblox setgroup <id>` stores a group ID in the `roblox` config module. `.roblox group`, `.roblox roles`
and `.roblox rank` use it when no ID is given. If it is unset, they fall back to the group ID saved on the
developer dashboard (`roblox_group`), read-only. Saving an ID **does not verify group ownership**.

## API behaviour and limits

`core/roblox.py` is the only place these commands touch the network.

- **Fixed hosts.** Every URL is built from a constant `*.roblox.com` host plus a validated numeric ID or
  a URL-encoded username. User input never selects the host, and redirects are not followed.
- **Validation.** Usernames must match `[A-Za-z0-9_]{1,20}`. IDs must be positive integers below 2^63,
  either bare or extracted from a matching `roblox.com` link kind.
- **Read-only.** Only `GET` and the username-resolution `POST` are used. No credentials are sent.
- **Bounded responses.** Bodies over 512 KiB are refused; JSON parse failures become a plain user error.
- **Pacing and caching.** At most 4 concurrent Roblox requests per process, spaced at least 100 ms apart,
  with successful responses cached for 60 seconds in a bounded 256-entry cache.
- **Rate limits.** A `429` puts the client on a 30-second cooldown and reports it, instead of retrying
  into Roblox's limiter. Roblox limits by IP, so a busy shared host can still hit them.
- **Optional detail degrades.** Thumbnails, vote counts and favorite counts are best effort: a failure
  drops that field rather than failing the lookup. Only `https` thumbnail URLs are used.

Failures surface as short user-facing messages ("Roblox didn't respond", "Roblox couldn't find that",
"Roblox is rate-limiting me"). Nothing is retried silently.

## Privacy

Only public Roblox data is requested, and only what a command needs. Linking is opt-in and reversible.
Veil does not collect Roblox credentials, does not read private profiles, and does not track members
across servers. Cached responses live in process memory for at most 60 seconds.

## Testing

`tests/test_roblox.py` covers input validation, host/credential constraints, caching, the size cap, rate
limit cooldowns, upstream and network failures, embed rendering and pagination limits, permission gates,
the linking flow (including expired and already-verified codes) and a real SQLite round trip. All Roblox
responses are mocked; no test contacts Roblox or Discord. Live Roblox behaviour has not been verified
against production endpoints.
