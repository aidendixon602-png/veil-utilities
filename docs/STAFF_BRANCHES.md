# Staff branches

Branch-scoped staff management is exposed as **slash commands** (`/appoint`, `/manage`, `/unsuspend`,
`/terminate`, and `/branch` for setup). Branch, rank and action options use Discord's select/autocomplete
lists, so managers pick from configured branches instead of typing names.

## Quick setup (server owner or bot developer)

1. Create a branch and set the default Suspended role and staff log channel:

   ```
   /branch create name:Police suspended_role:@Suspended log_channel:#staff-logs
   ```

2. Add the branch's ranks **lowest to highest**, each mapped to an existing Discord role. The bot must be
   able to manage those roles (its top role must be above them), and a role can only belong to one rank in
   one branch.

   ```
   /branch rankadd branch:police name:Cadet role:@Cadet
   /branch rankadd branch:police name:Officer role:@Officer
   /branch rankadd branch:police name:Sergeant role:@Sergeant
   ```

3. Set which rank may manage the branch (1-based position; defaults to the highest rank):

   ```
   /branch settings branch:police manager_rank:3
   ```

   Optional: `/branch manager branch:police action:Add role:@HR` grants an extra manager role, or
   `user:@Manager` grants an extra manager user. `/branch settings` can also set a branch-only
   `suspended_role` or turn off `cumulative` rank roles (see below).

4. Check the configuration with `/branch list`, current membership and suspensions with
   `/branch staff branch:police`, or change the log channel / default Suspended role later with
   `/branch log`.

## Day-to-day commands

| Command | What it does |
| --- | --- |
| `/appoint branch user [rank] [reason]` | Hires the member into that branch. Defaults to the entry rank; by default (cumulative ranks) they receive that rank's role and every lower rank's role as well. |
| `/manage branch user action:Promote [reason]` | Moves them up one rank, adding the next rank's role (cumulative mode) or swapping roles (non-cumulative mode). |
| `/manage branch user action:Demote [reason]` | Moves them down one rank. At the lowest rank, use `/terminate` to remove them. |
| `/manage branch user action:Suspend duration:7d [reason]` | Saves all of their current role IDs, removes that branch's staff roles and adds the Suspended role. Duration accepts `10m`, `2h30m`, `7d`, etc. |
| `/unsuspend user [branch] [reason]` | Removes the Suspended role and restores the saved roles. Omit `branch` to restore every active suspension. Also runs automatically when the timer expires. |
| `/terminate branch user [reason]` | Removes only that branch's rank roles (other branches are untouched) and clears any suspension for that branch. |

## Permissions and safety

- **Server owner and bot developers** can configure branches and act in every branch.
- **Branch managers** must be members of that branch (hold one of its rank roles) and hold a rank at or
  above `manager_rank`, an extra configured manager role/user, or Veil `Manager` permission. They can
  only act **inside their own branch**, never on themselves, and never on anyone ranked at or above their
  own level in that branch.
- All normal protections still apply: protected people, the server owner, bot developers, Discord role
  hierarchy (actor and bot) and Veil permission rank hierarchy. A manager cannot promote someone into a
  rank at or above their own level.
- Suspensions are stored per `(server, user, branch)`, so a user suspended in Police can still be
  unsuspended in Police without affecting Fire; the Suspended role is removed once their last suspension
  ends. The expiry sweep runs once a minute. If a member leaves the server while suspended, the saved
  roles cannot be restored and the suspension record is cleared on expiry or `/unsuspend`.

## Audit log

Every appointment, promotion, demotion, suspension, unsuspension (manual or automatic) and termination
is recorded in the `staff_audit` table with actor ID, target ID, branch, action, details and timestamp,
and posted as an embed with the actor, target, branch, rank/timing details, reason and time to:

- the configured staff log channel (`/branch log channel:#staff-logs`), and
- the existing `,logs` Commands route, plus a `,modlog` case card when a modlog channel is set.

Setup changes themselves are owner/developer-only and are not written to `staff_audit`.
