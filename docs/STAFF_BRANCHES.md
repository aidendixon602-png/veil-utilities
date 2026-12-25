# Staff branches

Branch-scoped staff management is exposed as **true slash commands** (`/appoint`, `/staff`,
`/unsuspend`, `/terminate`) plus owner/developer setup (`/branch`, `/setup`). Existing prefix
commands such as `.stripaccess` are untouched. Branch, rank and action options use Discord's
select/autocomplete lists, and user options use Discord's member picker.

## Quick setup (server owner or bot developer)

1. Create a branch and add its ordered rank ladder, lowest to highest. Each rank links to an
   existing Discord role that the bot can manage (the bot's top role must be above it):

   ```
   /branch create name:Police
   /branch rankadd branch:police name:Cadet role:@Cadet
   /branch rankadd branch:police name:Officer role:@Officer
   /branch rankadd branch:police name:Sergeant role:@Sergeant
   ```

2. Add the branch's starting roles — the roles given to every new hire on `/appoint`:

   ```
   /branch startingrole branch:police action:Add role:@Police Staff
   /branch startingrole branch:police action:Add role:@Cadet
   ```

   To set several at once, run `/branch setup` with no options. It posts a panel in the channel: pick the branch,
   pick Add or Remove, select up to 25 roles, then press **Apply**. Only the person who opened the panel can use it,
   and nothing changes if any picked role is above Veil's top role.

   If ranks are configured, `/appoint` also grants the first rank's role when it isn't already in
   the starting roles, so the member can be promoted later. `/branch settings cumulative:True`
   switches promotions from swapping rank roles to granting all lower ranks as well.

3. Choose the log channels and Suspended role:

   ```
   /setup hrlog channel:#hr-leadership-log
   /setup branchlog branch:police channel:#police-log
   /setup suspendedrole role:@Suspended
   ```

   `/setup suspendedrole` sets the server-wide default; `/branch settings suspended_role:@Suspended`
   overrides it for one branch. Use `/setup view` and `/branch list` to review the configuration.

## Day-to-day commands

| Command | What it does |
| --- | --- |
| `/appoint <branch> <user> [reason]` | Hires the member, granting the branch's starting roles (and the entry rank role if configured). |
| `/staff <action: Promote\|Demote\|Suspend> <branch> <user> [duration] [reason]` | Promotes up one rank, demotes down one rank, or suspends. `Suspend` requires a duration (`10m`, `2h30m`, `7d`, …). |
| `/unsuspend <branch> <user> [reason]` | Removes the Suspended role (if no other branch suspension is active) and restores the roles saved at suspension. |
| `/terminate <branch> <user> [reason]` | Removes only that branch's starting and rank roles; deletes the saved suspension roles for that branch. |

## Management roles and permissions

The HR management hierarchy (highest to lowest) is hardcoded in `core/staff.py`:

| # | Role | ID | Scope |
| --- | --- | --- | --- |
| 1 | Owner of Human Resources | `1533969201570779386` | All branches |
| 2 | Co-Owner of Human Resources | `1543424675072188479` | All branches |
| 3 | Human Resources Oversight | `1554530303056416778` | All branches |
| 4 | Director of Human Resources | `1536454459377455134` | All branches |
| 5 | Deputy Director of Human Resources | `1474359081270775902` | All branches |
| 6 | Associate Deputy Director | `1565016728239476766` | All branches |
| 7 | HR Leadership | `1527910666776739941` | All branches |
| 8 | Operations Manager | `1585153192822444032` | All branches |
| 9 | Branch Manager | `1474359000232366080` | Own branch only |
| 10 | Assistant Branch Manager | `1474358940732096595` | Own branch only |

- Only the server owner, bot developers and holders of these roles can use staff commands.
  `/branch` and `/setup` are restricted to the server owner and bot developers.
- If a member holds several management roles, the highest one determines their scope and rank.
- "Own branch" means holding a starting or rank role of that branch.
- Nobody can run a staff command on themselves or on someone of equal or higher rank, and nobody
  can promote or appoint someone to their own rank or higher. The server owner and bot developer
  are exempt from rank limits. Protected people, Discord role hierarchy and Veil permission
  hierarchy are enforced as usual.

## Full staff-system control (`/access`)

Server owner and bot developers only:

```
/access action:Add user:@TrustedManager
/access action:Remove user:123456789012345678
/access action:List
```

- `action` is a dropdown with `Add`, `Remove` and `List`.
- `user` is required for `Add` and `Remove` and ignored for `List`. Pick a member from the autocomplete
  list or paste a Discord user ID (or `<@id>` mention).
- Access is saved by user ID **per server**, so usernames changing never break it, and `/access list`
  shows the current username next to each stored ID.
- Users with full control can use every staff command, `/branch` and `/setup` in all branches without
  rank limits, but cannot use `/access` themselves, and still cannot use staff commands on themselves,
  the server owner, the bot developer or protected people.
- Every add/remove is recorded in `staff_audit` (actor, affected user, action, time) and posted to the
  HR leadership+ log channel.

## Suspensions, terminations and safety

- A suspension saves **only the branch roles actually removed**, removes those roles, and adds the
  Suspended role. `/unsuspend` restores those saved roles. The Suspended role is kept whenever the
  user still has an active suspension in another branch (including when one timer expires).
- Terminating a suspended user deletes their saved roles for that branch and removes the Suspended
  role only if no other suspension remains. Expired suspensions restore roles automatically on a
  1-minute loop; if the member has left, the suspension record is cleared.
- Before any role is added or removed, the bot checks that its own top role is above every role
  involved (starting roles, rank roles, Suspended role or saved roles). If any role is too high,
  managed or deleted, it shows an error and changes nothing.

## Logging

Every appointment, promotion, demotion, suspension, unsuspension (manual or automatic) and
termination is recorded in the `staff_audit` table with actor, target, branch, action, reason and
timestamp, creates a `.modlog` case, and posts an embed to both:

- the **HR leadership+** log channel (`/setup hrlog`), and
- the **branch** log channel (`/setup branchlog`), falling back to the HR log when unset.

Demotion logs also carry a reminder that **staff must still submit their own demotion logs manually**.
