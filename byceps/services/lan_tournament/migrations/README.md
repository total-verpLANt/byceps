# LAN Tournament Database Migrations

This directory contains database migration scripts for the BYCEPS LAN tournament module.

## Overview

BYCEPS uses **manual database migrations** - there is no automated migration tool like Alembic or Flyway. Database administrators apply SQL scripts manually after reviewing changes and creating backups.

This approach provides:
- Full control over schema changes
- Explicit review of all database modifications
- Clear audit trail of when and how changes were applied
- Predictable deployment process for production LAN parties

## BYCEPS Convention: No Database CASCADE

**CRITICAL:** Migrations in this module follow the BYCEPS convention of **no database-level cascade behaviors** (`ON DELETE CASCADE` or `ON DELETE SET NULL`), with the exceptions listed here. Do not add another one without listing it.

### Exceptions

| Script | Foreign key | `ON DELETE` |
|--------|-------------|-------------|
| 031 | `lan_tournament_templates.image_id` -> `lan_tournament_images` | `SET NULL` |
| 031 | `lan_tournament_drafts.image_id` -> `lan_tournament_images` | `SET NULL` |
| 032 | `lan_tournament_scheduled_actions.tournament_id` -> `lan_tournaments` | `CASCADE` |
| 034 | `lan_tournament_waitlist_entries.team_id` -> `lan_tournament_teams` | `CASCADE` |
| 034 | `lan_tournament_team_search_posts.tournament_id` -> `lan_tournaments` | `CASCADE` |
| 034 | `lan_tournament_team_search_posts.team_id` -> `lan_tournament_teams` | `CASCADE` |
| 034 | `lan_tournament_team_invitations.tournament_id` -> `lan_tournaments` | `CASCADE` |
| 034 | `lan_tournament_team_invitations.team_id` -> `lan_tournament_teams` | `CASCADE` |
| 036 | `lan_tournament_match_rulings.tournament_id` -> `lan_tournaments` | `CASCADE` |
| 036 | `lan_tournament_match_rulings.match_id` -> `lan_tournament_matches` | `CASCADE` |
| 036 | `lan_tournament_disqualifications.tournament_id` -> `lan_tournaments` | `CASCADE` |

So deleting a tournament, a team or a match also deletes these rows in the database. 028, 029, 030 and 033 add no cascading key.

### Why No CASCADE?

All other foreign keys use the default `ON DELETE NO ACTION` behavior. Cleanup of dependent entities is handled **explicitly at the application service layer**:

- **Full audit trail**: Every deletion is logged with domain events
- **Business logic control**: Application decides deletion order and rules
- **Event emission**: Signals notify other parts of system of deletions
- **Transaction safety**: Service layer controls transaction boundaries
- **No accidental data loss**: Database won't silently cascade deletes (except as listed above)

### Application-Level CASCADE Implementation

Deletion operations are handled in service layer:

- `tournament_service.py::delete_tournament()` - Deletes the tournament and its dependencies; log entries are kept, and a `tournament-deleted` entry is written
- `tournament_team_service.py::delete_team()` - Removes team references, then deletes team

See `/workspace/tests/unit/services/lan_tournament/test_tournament_deletion.py` for comprehensive tests of CASCADE behavior.

## Available Migrations

### 001_create_lan_tournament_schema.sql

Creates the complete LAN tournament schema with 6 tables:

1. **lan_tournaments** - Main tournament registry
2. **lan_tournament_teams** - Team definitions
3. **lan_tournament_participants** - Player registrations
4. **lan_tournament_matches** - Match records
5. **lan_tournament_match_contestants** - Match participants (teams or individuals)
6. **lan_tournament_match_comments** - Match discussion

**Features:**
- Transaction-wrapped (atomic apply)
- Idempotent (`IF NOT EXISTS` clauses)
- All CHECK constraints for data validation
- All UNIQUE constraints for data integrity
- All indexes for query performance
- Zero CASCADE behaviors (BYCEPS convention)

### 003_add_soft_delete_columns.sql

Adds soft-delete support to participants and teams:

1. **`removed_at` column** on `lan_tournament_participants` — nullable timestamp marking soft-deleted rows
2. **`removed_at` column** on `lan_tournament_teams` — same for teams
3. **Tightened constraint** `ck_exactly_one_contestant` — replaces `ck_at_most_one_contestant` so match contestants always reference exactly one team or participant
4. **Partial indexes** `ix_lan_tournament_participants_active` and `ix_lan_tournament_teams_active` — efficient lookup of active (non-deleted) rows

**Why soft-delete?** During ONGOING tournaments, participants/teams removed (e.g. ticketless) must keep their rows so that `lan_tournament_match_contestants` foreign keys remain valid. The service layer re-joins soft-deleted participants by clearing `removed_at` instead of inserting a new row, avoiding `UniqueConstraint('tournament_id', 'user_id')` conflicts.

**Rollback:** `rollback_003.sql`

### 012_add_log_entries.sql

Creates the `lan_tournament_log_entries` audit log table:

1. **`id UUID`** primary key — application-generated uuid7
2. **`occurred_at TIMESTAMPTZ NOT NULL`** — when the event happened, indexed via `ix_lan_tournament_log_entries_occurred_at` for the retention purge
3. **`event_type TEXT NOT NULL`** — event discriminator string
4. **`tournament_id UUID NOT NULL`** — FK to `lan_tournaments.id`, indexed via `ix_lan_tournament_log_entries_tournament_id`
5. **`initiator_id UUID NULL`** — nullable FK to `users.id` (system-triggered entries have no initiator)
6. **`data JSONB NOT NULL DEFAULT '{}'::jsonb`** — structured payload

Shape mirrors the stock tourney log table. Zero CASCADE behaviors (BYCEPS convention).

**Rollback:** `rollback_012.sql` (drops both indexes, then table)

**Retention:** `byceps purge-lan-tournament-log-entries --older-than-days N [--dry-run]` (default 365 days) hard-deletes older entries; `--dry-run` only reports the count.

### 013_drop_log_entry_tournament_fk.sql

Drops `fk_lan_tournament_log_entries_tournament_id`; the `tournament_id` column, its `NOT NULL` constraint and its index stay.

**Why:** with the FK, deleting a tournament had to delete its log entries first, so the audited role could erase its own trail. Entries now outlive their tournament; only the retention purge removes them.

**Rollback:** `rollback_013.sql` — re-adds the FK. It fails once any tournament has been deleted since 013, and it does not delete the orphaned entries to force it through.

### 014_add_tournament_orga.sql

Creates the `lan_tournament_orgas` table, recording which users are assigned as organizers ("orgas") of a given tournament:

1. **`id UUID`** primary key — application-generated uuid7
2. **`tournament_id UUID NOT NULL`** — FK to `lan_tournaments.id`, indexed via `ix_lan_tournament_orgas_tournament_id`
3. **`user_id UUID NOT NULL`** — FK to `users.id`, indexed via `ix_lan_tournament_orgas_user_id`
4. **`assigned_at TIMESTAMPTZ NOT NULL`** — when the assignment was made
5. **`assigned_by_id UUID NULL`** — nullable FK to `users.id` (fixture- and system-created assignments have no initiator)
6. **`duties TEXT NULL`** — optional free-text description of the orga's responsibilities

`uq_lan_tournament_orgas_tournament_user` — `UNIQUE (tournament_id, user_id)` — mirrors `DbMembership.__table_args__` in `orga_team/dbmodels.py` and guards against a double-submit of the assign form creating two rows for the same person. Zero CASCADE behaviors (BYCEPS convention).

The readiness migration on `prd/f04-match-ready` is numbered 021 after its
rebase onto `prd/fixes`; this orga migration and rollback remain numbered 014.

**Rollback:** `rollback_014.sql` (drops both indexes, then table)

#### Required follow-up: apply migration 015

This migration ships with a NEW permission, `lan_tournament.orga_assign`.
Permissions are registered in code (`permissions.py`), but the mapping from a
role to its permissions lives in the database, so deploying the code alone
grants it to nobody. Until it is granted, the "Assign orga" form does not
render, `POST .../orgas/assign` and `.../orgas/<user_id>/revoke` answer `403`,
and no tournament orga can be appointed — the whole feature is inert while
looking merely empty. Observed on staging after this branch was deployed.

**Apply `015_grant_orga_assign_permission.sql` after this one.** Do not reach
for `import-roles`: it is create-only and cannot add a permission to a role
that already exists (it reports `Imported 0 roles, skipped 2 roles` and changes
nothing). 015's header explains why, quoting the `continue` in
`impex_service._create_roles()` that skips the assignment loop.


### 015_grant_orga_assign_permission.sql

Data-only; no schema change. Grants `lan_tournament.orga_assign` to every role
that already holds `lan_tournament.administrate`, plus the canonical
`lan_tournament_admin` role by name. Data-driven rather than hardcoded, because
a deployment need not use the role from `lan_tournament_roles.toml` — staging
does not — and naming one role would silently fix nothing on the installations
that need it most.

Idempotent via `ON CONFLICT DO NOTHING` against the
`(role_id, permission_id)` primary key, so a re-run is a no-op and an install
already granted by hand is left alone. Transaction-wrapped.

Note: BYCEPS resolves a session's permissions on every request, not at login
(`byceps/util/user_session.py::get_current_user`, called from each
blueprint's `before_app_request`). The grant takes effect on the very next
request — no re-login needed.

Note: check the highest migration number in the integration base and sibling
branches before adding another migration.

**Rollback:** `rollback_015.sql` — revokes the permission from every role that
holds it. Not a precise undo: after `ON CONFLICT DO NOTHING`, a row granted by
015 is indistinguishable from one granted by hand beforehand, so record the
current grants first if any were deliberate. Existing rows in
`lan_tournament_orgas` are untouched — already-appointed orgas keep their
scoped site-side rights, which are checked against that table rather than this
permission.

### 016_add_tournament_requests.sql

Creates the `lan_tournament_requests` table, the user-facing propose-a-
tournament queue (PRD §22), and adds `lan_tournaments.created_from_request_id`
linking an accepted request to the tournament it produced:

1. **`id UUID`** primary key — application-generated uuid7
2. **`party_id TEXT NOT NULL`** — FK to `parties.id`, indexed via
   `ix_lan_tournament_requests_party_id`
3. **`number INTEGER NOT NULL`** — sequential per-party request number (e.g.
   `#0142`), allocated as `MAX(number)+1`; `ck_lan_tournament_requests_number`
   requires it positive
4. **`uq_lan_tournament_requests_party_number`** — `UNIQUE (party_id, number)`
   backs that per-party sequence
5. **`proposer_id UUID NOT NULL`** — FK to `users.id`, indexed via
   `ix_lan_tournament_requests_proposer_id`
6. **`status TEXT NOT NULL`** — one of the five request statuses, indexed via
   `ix_lan_tournament_requests_status` for the admin queue filter
7. **`created_at TIMESTAMPTZ NOT NULL`** / **`updated_at TIMESTAMPTZ NULL`**
8. **`name`, `game`, `game_format`, `elimination_mode`, `description`** — all
   `TEXT NOT NULL`; **`team_size INTEGER NOT NULL`**
   (`ck_lan_tournament_requests_team_size` requires `>= 1`) and
   **`participant_limit INTEGER NOT NULL`**
   (`ck_lan_tournament_requests_limit` requires `>= 2`)
9. **`preferred_start_time` / `preferred_end_time TIMESTAMPTZ NOT NULL`** —
   `ck_lan_tournament_requests_period` requires the end at or after the start
10. **`special_rules`, `notes`, `desired_template`** — all `TEXT NULL`
11. **`decided_at TIMESTAMPTZ NULL`**, **`decided_by_id UUID NULL`** (FK to
    `users.id`), **`rejection_reason TEXT NULL`** —
    `ck_lan_tournament_requests_rejection_reason` requires a reason once
    `status = 'rejected'`
12. **`created_tournament_id UUID NULL`** — FK to `lan_tournaments.id`, set
    once the request is accepted and a tournament created from it
13. **`ix_lan_tournament_requests_created_tournament_id`** — partial index on
    `created_tournament_id` (`WHERE created_tournament_id IS NOT NULL`); backs
    `unlink_created_tournament_flush`'s lookup by created tournament during
    `delete_tournament`'s cascade, and the
    `fk_lan_tournament_requests_created_tournament_id` FK check that Postgres
    runs against this table on every `lan_tournaments` row delete

The inverse link, `lan_tournaments.created_from_request_id UUID NULL`, is
guarded by the partial unique index
`uq_lan_tournaments_created_from_request_id` (`WHERE created_from_request_id
IS NOT NULL`) — the PRD §26 idempotency guard: a second create from the same
request cannot produce a second tournament. Zero CASCADE behaviors (BYCEPS
convention).

Note: the branch `prd/f15-dispute-review` also uses 016
(`016_add_match_dispute_and_score_history.sql`). This collision is a deliberate,
accepted decision -- whichever of the two branches is merged second must
renumber its migration, its rollback and its README entry before merging.

**Rollback:** `rollback_016.sql` (drops the partial unique index, the
`created_from_request_id` column, all four request indexes, then deletes every
`lan_tournament_log_entries` row whose `event_type` starts with
`'tournament-request-'` before dropping the table — irreversible: all request
audit history is lost)

Note: `ix_lan_tournament_requests_created_tournament_id` was added to this file
after its first commit; an operator who already applied an earlier version
should re-run 016 — every statement is idempotent, so the re-run only adds
the missing index and changes nothing else.

Note: `rollback_016.sql` requires PostgreSQL 11 or higher (it calls
`starts_with()`).

#### Required follow-up: apply migration 017

This migration's feature ships with TWO new permissions,
`lan_tournament.request_view` and `lan_tournament.request_decide`
(`permissions.py`). Permissions are registered in code but the mapping
from a role to its permissions lives in the database, so deploying the
code alone grants them to nobody. Until 017 is applied, every request
admin route (queue, detail, accept, reject, edit) answers `403` and the
nav tab is hidden, while participants can keep submitting requests
through the site surface.

**Apply `017_grant_tournament_request_permissions.sql` after this
one.** Do not reach for `import-roles`: it is create-only and cannot
add a permission to a role that already exists. See 017's header for
the fuller writeup (the same reasoning as 015, for `orga_assign`).

### 017_grant_tournament_request_permissions.sql

Data-only; no schema change. Grants both `lan_tournament.request_view`
and `lan_tournament.request_decide` to every role that already holds
`lan_tournament.administrate`. Data-driven rather than hardcoded, because
a deployment need not use the role from `lan_tournament_roles.toml` —
staging does not — and naming one role would silently fix nothing on
the installations that need it most. `lan_tournament_viewer` gets
neither permission: it is read-only and request review is a privileged
action.

There is no `authz_permissions` table to populate first —
`authz_role_permissions.permission_id` carries no foreign key;
permissions exist only as strings registered in code at app start.

Idempotent via `ON CONFLICT DO NOTHING` against the
`(role_id, permission_id)` primary key, so a re-run is a no-op and an
install already granted by hand is left alone. Transaction-wrapped.

Note: BYCEPS resolves a session's permissions on every request, not at
login (`byceps/util/user_session.py::get_current_user`, called from
each blueprint's `before_app_request`). The grant takes effect on the
very next request — no re-login needed.

Note: the branch `prd/f05-dq-reasons` also uses 017. This collision is
a deliberate, accepted decision -- whichever of the two branches is
merged second must renumber its migration, its rollback and this
README entry before merging.

**Rollback:** `rollback_017.sql` — revokes both permissions from every
role that holds either one. Not a precise undo: after
`ON CONFLICT DO NOTHING`, a row granted by 017 is indistinguishable
from one granted by hand beforehand, so record the current grants
first if any were deliberate. Every other grant, including
`lan_tournament.administrate` itself, is untouched.

### 018_add_tournament_images.sql

Creates the `lan_tournament_images` table, the uploaded cover images of the
admin create wizard, and adds `lan_tournaments.image_id`, `image_alt_text` and
`creation_token`:

1. **`id UUID`** primary key -- application-generated uuid7
2. **`party_id TEXT NOT NULL`** -- FK to `parties.id`; leads the composite
   index `ix_lan_tournament_images_party_id_created_at` (`party_id,
   created_at`), which backs the per-party picker and the lookup of old
   unreferenced images
3. **`creator_id UUID NOT NULL`** -- FK to `users.id`, the uploader
4. **`created_at TIMESTAMPTZ NOT NULL`**
5. **`filename TEXT NOT NULL`** -- display data only;
   `ck_lan_tournament_images_filename_length` requires 1 to 200 characters
6. **`image_type TEXT NOT NULL`** -- `ImageType` member name in lower case;
   `ck_lan_tournament_images_image_type` allows `jpeg`, `png` and `webp`
7. **`width` / `height INTEGER NOT NULL`** --
   `ck_lan_tournament_images_dimensions` requires both positive
8. **`byte_size INTEGER NOT NULL`** -- `ck_lan_tournament_images_byte_size`
   requires it positive

On `lan_tournaments`:

- **`image_id UUID NULL`** -- FK `fk_lan_tournaments_image_id` to
  `lan_tournament_images.id`, indexed via `ix_lan_tournaments_image_id`
  (backs the reference check on image deletion)
- **`image_alt_text TEXT NULL`** -- per-tournament alt text; empty or NULL
  means decorative
- **`creation_token UUID NULL`** -- idempotency token of a create, guarded by
  the partial unique index `uq_lan_tournaments_creation_token` (`WHERE
  creation_token IS NOT NULL`), so a double submit cannot produce a second
  tournament

The foreign key is added inside a `DO $$` block that checks `pg_constraint`
by name: PostgreSQL has no `ADD CONSTRAINT IF NOT EXISTS`, and this is the
first idempotent `ADD CONSTRAINT` in this module. Zero CASCADE behaviors
(BYCEPS convention).

Note: the branch `prd/f07-waitlist` also uses 018
(`018_add_waitlist.sql`). This collision is a deliberate, accepted decision --
whichever of the two branches is merged second must renumber its migration,
its rollback and its README entry before merging.

Note: the purge-on-upload of abandoned images (decision D2, mentioned in the
header comment of `018_add_tournament_images.sql`) was replaced by the manual
Wartung tab on 2026-09-30. Uploading no longer deletes anything.

The same file also grants `lan_tournament.maintain` (Wartung tab) to every
role that holds `lan_tournament.administrate`: data-driven, no permission
table, `ON CONFLICT DO NOTHING`, so it is idempotent and takes effect on the
next request. `import-roles` is create-only and would not apply it to existing
roles. Staging/prod already on 018: re-run the updated 018; do not run
rollback_018 (it drops the image table and the image columns).

**Rollback:** `rollback_018.sql` (revokes every `lan_tournament.maintain`
grant -- not a precise undo, it also revokes hand-made grants -- then drops
the token index, the image index, the
FK, the three `lan_tournaments` columns, the images index, then the table --
irreversible: all image rows and every tournament's image link, alt text and
creation token are lost; the files under `data/` stay on disk)

### 019_add_tournament_seedings.sql

Creates the `lan_tournament_seedings` table, the server-held seeding draft of a
LAN tournament (PRD F-10), one row per `(tournament_id, target)`:

1. **`id UUID`** primary key -- application-generated uuid7
2. **`tournament_id UUID NOT NULL`** -- FK `fk_lan_tournament_seedings_tournament_id`
   to `lan_tournaments.id`
3. **`target VARCHAR(40) NOT NULL`** -- `initial`, `playoff` or
   `ffa:<SE|WB|LB>:<round>`, enforced by `ck_lan_tournament_seedings_target`
4. **`seed_code TEXT NOT NULL`** -- the self-contained seed code the orga edits
5. **`version INTEGER NOT NULL DEFAULT 1`** -- optimistic-locking counter;
   `ck_lan_tournament_seedings_version` requires at least 1
6. **`generated_seed_code TEXT NULL`**, **`generated_at TIMESTAMP NULL`** --
   the code the bracket or lobbies were last generated from
7. **`updated_by UUID NULL`** -- FK `fk_lan_tournament_seedings_updated_by` to
   `users.id`
8. **`roster_snapshot JSONB NOT NULL DEFAULT '[]'`** -- `{"id", "label",
   "joined_late"}` entries of the roster the code was built for;
   `joined_late` is optional (absent means false) and marks an entrant a
   re-seed appended, until the next generation; `[]` is valid (legacy drafts)
9. **`created_at` / `updated_at TIMESTAMP NOT NULL`** -- naive, as in the dbmodel

`uq_lan_tournament_seedings_tournament_target` (`tournament_id, target`) backs
every lookup by tournament; there is no further index. No CASCADE behaviors
(BYCEPS convention).

Note: no other `prd/*` branch holds 019 (checked with `git ls-tree` on
2026-09-30). The next migration of this epic is `020_add_playoff_phase.sql`.
If a sibling branch merged first takes 019, renumber this migration, its
rollback and its README entry before merging.

**Rollback:** `rollback_019.sql` (drops the table -- irreversible: all seeding
drafts, generated codes and roster snapshots are lost; brackets already
generated stay untouched)

Sets `SET LOCAL lock_timeout = '5s'`: if another session holds a lock on
the table, the script aborts after 5 s instead of queueing the site behind it.
Re-run it in a quiet moment. This also applies to `rollback_019.sql`.
The timeout aborts the transaction; idempotency is unchanged. Undo timeout
edits only in these files, never by executing the destructive rollback script.

### 020_add_playoff_phase.sql

Adds the optional playoff phase of a LAN tournament (PRD F-10).

On `lan_tournaments`:

- **`playoff_game_format`, `playoff_elimination_mode`,
  `playoff_release_mode TEXT NULL`** and **`playoff_group_count`,
  `playoff_qualifiers_per_group`, `playoff_qualifier_count INTEGER NULL`** --
  the playoff configuration, all NULL or one complete shape, enforced by
  `ck_lan_tournaments_playoff_config` (round robin groups into a bracket, or
  highscore into FFA lobbies)
- **`playoff_auto_release_suspended BOOLEAN NOT NULL DEFAULT FALSE`**,
  **`playoff_released_at TIMESTAMP NULL`**, **`playoff_released_by UUID NULL`**
  (FK `fk_lan_tournaments_playoff_released_by` to `users.id`) -- release state
- **`leaderboard_closed_at TIMESTAMP NULL`** -- backs "close qualification"

On `lan_tournament_matches`:

- **`phase SMALLINT NOT NULL DEFAULT 1`** -- 1 main phase, 2 playoffs
  (`ck_lan_tournament_matches_phase`); existing rows become phase 1.
  `ix_lan_tournament_matches_tournament_phase` (`tournament_id, phase`)
- **`seeding_target VARCHAR(40) NULL`** -- the seeding draft that generated the
  match (`initial`, `playoff`, `ffa:<pool>:<round>`; the losers round a
  winners round comes with carries the winners target); NULL for matches made
  without a draft. `ix_lan_tournament_matches_tournament_seeding_target`
  (`tournament_id, seeding_target`) backs the delete-by-target of a
  regeneration

New table **`lan_tournament_qualification_decisions`**: an orga's ordering of a
tie, one row per `(tournament_id, scope)`
(`uq_lan_tournament_qualification_decisions_scope`). `ordered_contestant_ids`
is a JSON array string; `ck_lan_tournament_qualification_decisions_reason`
rejects a reason that is empty after trimming spaces, tabs and line breaks.
FKs `fk_lan_tournament_qualification_decisions_tournament_id` and
`..._decided_by`. No CASCADE behaviors (BYCEPS convention).

Every added constraint is guarded by a `pg_constraint` lookup, so a re-run is
a no-op.

Note: the branch `prd/f12-substitutes` also uses 020
(`020_add_team_membership_history.sql`). This collision is a deliberate,
accepted decision (policy: next number actually up) -- whichever of the two
branches is merged second must renumber its migration, its rollback and its
README entry before merging.

**Rollback:** `rollback_020.sql` (drops the decisions table, the seeding target
index and column, the phase index, check and column, then the playoff
check, FK and ten columns -- irreversible: all decisions, playoff configuration and release state are lost, and once
playoffs ran the phase-2 matches lose their marker and become
indistinguishable from phase-1 matches; do not run it after playoffs were
generated)

Sets `SET LOCAL lock_timeout = '5s'`: if another session holds a lock on
the table, the script aborts after 5 s instead of queueing the site behind it.
Re-run it in a quiet moment. This also applies to `rollback_020.sql`.
The timeout aborts the transaction; idempotency is unchanged. Undo timeout
edits only in these files, never by executing the destructive rollback script.

### 021_add_match_ready_columns.sql

F-04 match-ready system: per-side readiness claims on `lan_tournament_matches`:

1. **`occupied_since TIMESTAMP NULL`** — set when both sides of a match are fixed (backfilled for existing fully-occupied matches from contestant creation timestamps)
2. **`ready_at_a` / `ready_at_b TIMESTAMP NULL`** — per-side readiness claim timestamps
3. **`ready_by_a` / `ready_by_b UUID NULL`** — FK to `users.id`; who claimed readiness per side
4. **`both_ready_notified_at TIMESTAMP NULL`** — ready-email marker; cleared on revocation so emails stay suppressed until readiness is newly claimed

Zero CASCADE behaviors (BYCEPS convention). Idempotent (`IF NOT EXISTS`), transaction-wrapped.
There is no revocation record: un-ready clears the side's claim, and the
`match-ready-revoked` audit entry is the only trace.

**Rollback:** `rollback_021.sql` (drops the added columns)

**Staging note:** 021 was edited in place (readiness never reached production,
so no new migration number). A database that already ran the earlier 021 keeps
five extra nullable columns (`ready_revoked_at/by/reason/side/role`). They are
harmless: nothing reads or writes them, and `rollback_021.sql` no longer drops
them. Optional cleanup, a **human action** that nobody runs without approval
(never run by agents or scripts):

```sql
ALTER TABLE lan_tournament_matches DROP COLUMN IF EXISTS ready_revoked_at, DROP COLUMN IF EXISTS ready_revoked_by, DROP COLUMN IF EXISTS ready_revoked_reason, DROP COLUMN IF EXISTS ready_revoked_side, DROP COLUMN IF EXISTS ready_revoked_role;
```


### 022_add_match_readiness_integrity.sql

Additive repair after **021**: BIGINT pairing generation/readiness revision,
nullable retained-pair pointer and two invitation holds; retained opponent
snapshots and recipient invitation work. SQL types, named checks, uniqueness,
defaults and indexes match the ORM. UUID IDs have application uuid7 defaults,
not server defaults; historical inserts use `gen_random_uuid()`.

**Human approval is required before deployment, activation or rollback.** Local
verification is not server authorization. Recheck the highest migration number
in the integration base and sibling branches before merging:

```bash
ls byceps/services/lan_tournament/migrations/[0-9][0-9][0-9]_*.sql | sort
```

022 was free on this snapshot. If occupied, reconcile/renumber apply, rollback,
README and tests together. Never repurpose 021 or orga `rollback_014.sql`.
Prerequisites: base schema through 020 and 021, PostgreSQL 13+, reviewed backup
and maintenance window. Do not blindly replay the old chain (003 is not
idempotent). Both 022 scripts use `BEGIN`/`COMMIT` and
`SET LOCAL lock_timeout = '5s'`; lock contention aborts atomically. Re-run in a
quiet window. Catalog guards are relation-scoped; repeat apply/rollback is safe.

**Backfill/activation contract:** readiness was never deployed. 022 does not
invent or modify Ready actors, timestamps, revocations or the legacy inert
`both_ready_notified_at`. Exactly two distinct active, tournament-owned real
contestants are ordered by `(created_at, id)`. Placeholder slots and FFA are
excluded; phase 2 uses `playoff_game_format`, not the main format. Known current
pair timing is the later of `occupied_since` and current side insertion times;
if original occupancy is unknown, pair start remains NULL. Original occupancy
is untouched. Existing unconfirmed ONGOING audiences (all active team members,
not only captains) get `delivery_unknown`, attempts 0 and no acceptance/lease
facts. Reapplication preserves recorded acceptance and other known work facts.
Pre-start rows get pair snapshots but **no invitations until actual start**:
the repaired start/reconciliation path creates pending work then. Unknown
historical delivery needs explicit human resend judgment, never automatic bulk
resend. Both-ready does not trigger a second email.

After human approval, stop web/workers, apply SQL before activating repaired
code, verify parity/backfill and deploy the matching repaired application:

```bash
docker compose stop web worker
docker compose exec -T db psql -v ON_ERROR_STOP=1 -U byceps byceps < \
  byceps/services/lan_tournament/migrations/022_add_match_readiness_integrity.sql
docker compose start web worker
```

Native equivalent (after backup/approval, with matching code installed):

```bash
systemctl stop byceps-web byceps-worker
psql -v ON_ERROR_STOP=1 -U byceps -h localhost byceps -f \
  /opt/byceps/byceps/services/lan_tournament/migrations/022_add_match_readiness_integrity.sql
systemctl start byceps-web byceps-worker
```

**Rollback is data-losing:** permanently removes new pairing/work history,
generation/revision and hold facts. Back up first and obtain separate human
approval; stop repaired code and install compatible pre-repair code before
restarting. All 021 columns/constraints, orga 014 and audit FK hardening survive.
No retained pairing/work FK points back to deletable live match, tournament or
contestant rows. Only invitation recipient references `users`; the live match
pointer references retained pairing. Application explicitly closes/suppresses
facts before deletion/regeneration; there is no database cascade.

```bash
docker compose stop web worker
docker compose exec -T db psql -v ON_ERROR_STOP=1 -U byceps byceps < \
  byceps/services/lan_tournament/migrations/rollback_022.sql
# Install compatible pre-repair application before restarting web/worker.
docker compose start web worker
```

Native rollback while services are stopped:

```bash
psql -v ON_ERROR_STOP=1 -U byceps -h localhost byceps -f \
  /opt/byceps/byceps/services/lan_tournament/migrations/rollback_022.sql
```

Actual isolated PostgreSQL checks (serialize with the integration lock):

```bash
flock /tmp/opencode/f04-execution/integration.lock bash -c 'source /tmp/opencode/f04-execution/verification-preflight.env; "$PY" -m pytest tests/integration/services/lan_tournament/test_migration_match_readiness.py -q -o addopts="" -p no:cacheprovider'
```

### 023_add_dashboard_operational_timing.sql

Persistent facts of the cross-tournament orga dashboard (PRD F-03).

On `lan_tournaments`:

- **`operational_clock_elapsed_us BIGINT NOT NULL DEFAULT 0`** -- microseconds
  of active time; `ck_lan_tournaments_operational_clock_elapsed_us` requires
  `>= 0`
- **`operational_clock_running_since` / `operational_clock_activated_at
  TIMESTAMP NULL`** -- naive timestamps, like every timestamp of this module

On `lan_tournament_matches`: **`last_changed_at TIMESTAMP NULL`**, the
domain-only last-change time of a match.

Four new tables. Their tournament, match, party and actor IDs are snapshots
**without a foreign key**, so the history survives the deletion or
regeneration of the live rows:

1. **`lan_tournament_match_due_episodes`** -- one row per uninterrupted period
   of due demand. `opened_clock_us` / `closed_clock_us` are `BIGINT` (checked
   `>= 0`), `closed_at` and `closed_clock_us` are both NULL or both set
   (`ck_lan_tournament_due_episodes_close_pair`), and the partial unique index
   `uq_lan_tournament_due_episodes_open_match` (`match_id WHERE closed_at IS
   NULL`) allows one open episode per match. History is retained without
   limit, so two more partial indexes keep the hot reads off a sequential
   scan:
   `ix_lan_tournament_due_episodes_open_tournament` (`tournament_id WHERE
   closed_at IS NULL`) serves `list_open_due_episodes`, which every result
   write calls while it holds the tournament row lock, and
   `ix_lan_tournament_due_episodes_closed_match` (`match_id WHERE closed_at IS
   NOT NULL`) serves the per-fixture prior-episode facts of every dashboard
   snapshot and poll. `rollback_023.sql` needs no index statement: dropping
   the table drops its indexes
2. **`lan_tournament_match_escalation_acks`** -- one row per acknowledged
   episode revision (`uq_lan_tournament_escalation_ack_episode_revision`,
   `clock_us BIGINT`). `fk_lan_tournament_escalation_acks_episode_id` is the
   only foreign key of the four tables, without `ON DELETE`
3. **`lan_tournament_match_dashboard_annotations`** -- the shared pin of a
   live match, keyed by the match ID (`pin_pair` check: `pinned_at` and
   `pinned_by` are both NULL or both set)
4. **`lan_tournament_dashboard_party_thresholds`** -- the Wartung override of
   the traffic thresholds of one party, keyed by the party ID. Whole minutes:
   `1 <= yellow_minutes < red_minutes <= 1440`, each a named check. No row
   means the deployment default

Every microsecond column is `BIGINT`: an `INTEGER` holds only 35 min 47 s,
below the 45 min default red threshold.

**Unknown history stays unknown.** 023 backfills nothing: existing
tournaments keep an elapsed time of 0 and NULL timestamps, existing matches
keep a NULL `last_changed_at`. The dashboard shows such timing as unavailable.

**Cleanup contract.** There is no database cascade. The application removes
the pin row together with its match; due episodes, acknowledgements and party
thresholds are retained. No index is added for unconfirmed match frontiers or
active team memberships: no query needs one yet.

**Human approval is required before deployment, activation or rollback.**
Local verification is not server authorization. Recheck the highest migration
number in the integration base and sibling branches first; if 023 is occupied,
renumber apply, rollback, README and test together:

```bash
ls byceps/services/lan_tournament/migrations/[0-9][0-9][0-9]_*.sql | sort
```

Prerequisites: schema through 022, PostgreSQL 13+, reviewed backup and a
maintenance window. Both scripts use `BEGIN`/`COMMIT` and
`SET LOCAL lock_timeout = '5s'`: lock contention aborts atomically, re-run in a
quiet window. They are idempotent and every guard is scoped to its relation.
Apply before the tournaments start: 023 does not reconstruct the operational
clock of a tournament that already ran.

```bash
docker compose stop web worker
docker compose exec -T db psql -v ON_ERROR_STOP=1 -U byceps byceps < \
  byceps/services/lan_tournament/migrations/023_add_dashboard_operational_timing.sql
docker compose start web worker
```

Native equivalent (after backup/approval, with matching code installed):

```bash
systemctl stop byceps-web byceps-worker
psql -v ON_ERROR_STOP=1 -U byceps -h localhost byceps -f \
  /opt/byceps/byceps/services/lan_tournament/migrations/023_add_dashboard_operational_timing.sql
systemctl start byceps-web byceps-worker
```

**Rollback is data-losing:** it drops the four tables with every episode,
acknowledgement, pin and threshold override, then the three clock columns, the
elapsed check and `last_changed_at`. Nothing else is touched. Back up first,
obtain separate human approval, stop the dashboard code and install code that
predates 023 before restarting.

```bash
docker compose stop web worker
docker compose exec -T db psql -v ON_ERROR_STOP=1 -U byceps byceps < \
  byceps/services/lan_tournament/migrations/rollback_023.sql
# Install code that predates 023 before restarting web/worker.
docker compose start web worker
```

Native rollback while services are stopped:

```bash
psql -v ON_ERROR_STOP=1 -U byceps -h localhost byceps -f \
  /opt/byceps/byceps/services/lan_tournament/migrations/rollback_023.sql
```

Isolated PostgreSQL checks (the test creates and drops its own schemas on the
configured `byceps_test*` database; it refuses any other database name):

```bash
POSTGRES_DB=byceps_test pytest tests/integration/services/lan_tournament/test_migration_dashboard_timing.py -q -o addopts="" -p no:cacheprovider
```

#### 023: Pre-start requirement

The operational clock of a tournament starts when it goes from
`REGISTRATION_CLOSED` to `ONGOING` while 023 and the matching code are live,
runs only while it is `ONGOING`, and freezes on a pause. A tournament that
started earlier has no clock and never gets one, so a supported target party is
one **without a tournament that has already started** when 023 and the code go
live. Check it before applying, and record the database, the party and the time
of the check in the human report:

```sql
SELECT id, name, tournament_status
FROM lan_tournaments
WHERE party_id = '<party_id>'
  AND tournament_status IN ('ONGOING', 'PAUSED', 'COMPLETED', 'CANCELLED');
```

No row means the party is a supported target. A `CANCELLED` row alone does not
say whether that tournament ever ran: look at its matches. Any tournament found
makes the party an unsupported target for the full feature. Its tournaments
keep running, but their timing is unavailable (below). Support for such a party
needs a new authorization. A tournament created or moved straight into a
started status through service input has no clock history either.

#### 023: Unknown history

023 backfills nothing and the application invents nothing:

- A tournament with `operational_clock_activated_at IS NULL` has an unknown
  clock. The dashboard shows its timing as unavailable (tier unknown), refuses
  every acknowledgement for it (reason: clock unknown) and keeps its due matches
  in the conflict detection. Pause and resume never create time for it.
- A match with `last_changed_at IS NULL` has an unknown last change. It shows as
  unavailable until an actual domain change of that match (score, confirmation,
  contestants, readiness, walkover, removal) stamps it. A repeat of the same
  value, comments, pins and acknowledgements never do.
- The audit log and `updated_at` are not a clock authority and are never used
  to reconstruct either.

#### 023: Dashboard configuration

The deployment settings are read by `dashboard_config.py` when a request is
handled, never at import. `test_dashboard_config.py` pins this table.

| Key | Default | Allowed | Meaning |
|-----|---------|---------|---------|
| `LAN_TOURNAMENT_DASHBOARD_YELLOW_MINUTES` | `15` | whole minutes, 1 to 1440, below red | yellow from this alert interval |
| `LAN_TOURNAMENT_DASHBOARD_RED_MINUTES` | `45` | whole minutes, 1 to 1440, above yellow | red from this alert interval |
| `LAN_TOURNAMENT_DASHBOARD_POLL_SECONDS` | `30` | whole seconds, 5 to 300 | refresh interval the page and the poll announce |
| `LAN_TOURNAMENT_DASHBOARD_PAGE_SIZE` | `50` | whole number, 1 to 100 | rows per page; never a query parameter |

Per key the order is: app config key of that name, else the environment
variable of that name, else the default. The core assembles no such key into the
app config, so on a deployment the environment variable of the web processes
(admin and every site app) is the way to set it; restart them after a change.
The environment value is parsed as JSON: `20` is a number, while `20.0`, `true`,
`"20"`, `20s` and an empty value are refused. A value that is set but invalid
is an error, never a fallback to the next source. The checks run in a fixed
order (yellow, red, their order, poll, page size) with the error codes
`invalid_dashboard_yellow_minutes`, `invalid_dashboard_red_minutes`,
`invalid_dashboard_threshold_order`, `invalid_dashboard_poll_seconds` and
`invalid_dashboard_page_size`. A broken value is an operator error: the
dashboard routes answer `500`, while the Wartung card shows the error instead of
its form and the admin back link is hidden. The site back link reads no
settings and is unaffected.

A party override in the Wartung tab (permission `lan_tournament.maintain`)
replaces only yellow and red for that party, on both dashboards. Poll interval
and page size always come from the deployment. No row means the deployment
default. Changes are logged to the application log, not to the audit log.

#### 023: History retention

- Episodes, acknowledgements and party thresholds keep their tournament, match,
  party and actor IDs as snapshots, without a foreign key. They survive the
  deletion of a tournament, the regeneration of a bracket and an un-release;
  open episodes of removed matches are closed at the operation time and clock.
  The pin row of a match is removed with the match.
- They do not depend on the audit log. `purge_lan_tournament_log_entries` only
  deletes log entries. The audit entries `match-pinned`, `match-unpinned` and
  `match-acknowledged` can be purged and hold no comment: the acknowledgement
  row is the durable record of actor, time and comment.
- No application path or CLI removes episodes or acknowledgements. They stay
  until a human removes them, or until `rollback_023.sql` drops the tables. A
  party override is removed by a reset in the Wartung tab.

#### 023: Manual release responsibilities

The agent work ends at reviewed code, tests and documentation. These steps stay
with the human:

1. Approving and applying `023_add_dashboard_operational_timing.sql` (and any
   `rollback_023.sql`) on the target database, after a backup and with the
   pre-start check above.
2. Compiling the German message catalogue (`.mo`) on the server. The repository
   carries only `.po` files, and a new msgid stays English until the catalogue
   is compiled.
3. Staging QA with real data, including 360 px and the totalverplant theme, and
   the visual sign-off against the accepted design.
4. Git publication: commit, push and merge.

### 024_add_tournament_category.sql

Adds `lan_tournaments.category TEXT NOT NULL DEFAULT 'MAIN'`, guarded by
`ck_lan_tournaments_category` (`MAIN`, `FUN`, `STAGE`, `USER_ORGANIZED`).
On first application, existing request-derived tournaments are backfilled to
`USER_ORGANIZED`; all others receive `MAIN`. Repeated application preserves
category selections, including request-derived tournaments promoted to `MAIN`.
Request provenance and category are independent. Positions remain unchanged.
Apply after 023; `create_all()` does not migrate existing tables.

**Rollback:** `rollback_024.sql` removes only the category constraint and
column. Category selections are lost; tournaments, requests, provenance,
positions, images, creation tokens and orga assignments are preserved.

### 025_allow_single_group_playoffs.sql

Lets a round robin group phase with one group lead into playoffs. It drops and
re-adds `ck_lan_tournaments_playoff_config` with the round robin branch
changed from `playoff_group_count >= 2` to `playoff_group_count >= 1`. Every
other term is identical to 020 (which stays untouched). The new constraint
only widens the old one, so existing rows cannot violate it, and drop plus
re-add makes a re-run a no-op. The script takes an `ACCESS EXCLUSIVE` lock on
`lan_tournaments` for the length of its transaction. The dbmodel twin in
`dbmodels/tournament.py` carries the same bound, so `create_all()` already
builds the new constraint on a fresh schema. Apply after 024.

Verify after applying:

```sql
SELECT pg_get_constraintdef(oid) FROM pg_constraint
WHERE conname = 'ck_lan_tournaments_playoff_config';
```

The round robin branch must contain `playoff_group_count >= 1`.

**Rollback:** `rollback_025.sql` restores the `>= 2` bound with the 020 body.
It refuses (`rollback_025: N tournament(s) use one playoff group; change them
first`) while any tournament has `playoff_group_count = 1`, because the old
constraint would reject those rows. Change or remove such tournaments first,
then re-run the rollback.

Deployment requires human approval: apply 025 (and any rollback) on the target
database yourself, after a backup. It is a schema change; the application
does not apply it.

### 026_add_match_comment_context.sql

Adds the nullable `lan_tournament_match_comments.context TEXT` column, guarded
by `ck_lan_tournament_match_comments_context` (`context IS NULL OR context IN
('orga_confirmation')`). A comment written together with a manual orga match
confirmation carries `orga_confirmation`; every other comment keeps `NULL`.
Existing rows get `NULL`, so the new constraint cannot reject them. The column
uses `ADD COLUMN IF NOT EXISTS`, and the constraint is dropped and re-added,
so a re-run is a no-op. The dbmodel twin in `dbmodels/match_comment.py` names
the constraint the same, so `create_all()` already builds it on a fresh schema.
Apply after 025.

Verify after applying:

```sql
SELECT pg_get_constraintdef(oid) FROM pg_constraint
WHERE conname = 'ck_lan_tournament_match_comments_context';
```

The definition must allow `NULL` and `'orga_confirmation'` only.

**Rollback:** `rollback_026.sql` drops the constraint, then the column. The
orga confirmation markers are lost; the comments themselves are kept.

Deployment requires human approval: apply 026 (and any rollback) on the target
database yourself, after a backup. It is a schema change; the application
does not apply it.

### 028_add_waitlist.sql

Creates `lan_tournament_waitlist_entries`, the queue of users waiting for a free
slot of a full tournament. A closed entry stays as history. An entry is open
while `closed_at IS NULL`; `close_reason` is `promoted`, `left`, `removed`,
`joined` or `expired` (the tournament started or was cancelled while the entry
was open), guarded by `ck_lan_tournament_waitlist_entries_close_reason`.
Three pair checks keep optional column pairs consistent: `closed_at` with
`close_reason` (`..._closed_pair`), `prioritized_at` with `prioritized_by`, the
move of an entry to the head of the queue (`..._prioritized_pair`), and
`last_skip_reason` with `last_skipped_at`, the dedupe of the skip notification
(`..._skip_pair`). Every FK is named
`fk_lan_tournament_waitlist_entries_<column>` for `tournament_id`, `user_id`,
`closed_by` and `prioritized_by`. The partial unique index
`uq_lan_tournament_waitlist_entries_open_user` allows one open entry per
user and tournament; the partial index `ix_lan_tournament_waitlist_entries_open`
serves the queue order `(tournament_id, created_at, id)` of the open entries.
All timestamps are `TIMESTAMP WITH TIME ZONE`. The table carries its
constraints inline, so a re-run leaves an existing table untouched. The dbmodel
twin `DbTournamentWaitlistEntry` names every constraint and index the same, so
`create_all()` already builds the table on a fresh schema. Apply after 026
(027 is retired; see 039).

Verify after applying:

```sql
SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint
WHERE conrelid = 'lan_tournament_waitlist_entries'::regclass
ORDER BY conname;

SELECT indexname, indexdef FROM pg_indexes
WHERE tablename = 'lan_tournament_waitlist_entries'
ORDER BY indexname;
```

The first query must return the primary key, four `fk_` constraints and four
`ck_` constraints (`close_reason`, `closed_pair`, `prioritized_pair`,
`skip_pair`). The second must return the primary key index and the two partial
indexes `uq_lan_tournament_waitlist_entries_open_user` and
`ix_lan_tournament_waitlist_entries_open`, both with `WHERE (closed_at IS
NULL)`.

**Rollback:** `rollback_028.sql` drops the table. Every waitlist entry is lost,
open and closed. Participants already promoted from the waitlist are kept, and
so are the audit log entries of the waitlist events (they have no FK to the
table).

Deployment requires human approval: apply 028 (and any rollback) on the target
database yourself, after a backup. It is a schema change; the application
does not apply it.

### 029_add_substitutions.sql

Creates `lan_tournament_substitutions`, the record of a team member swapped for
a substitute. A row stays as history after the swap ends. `status` is
`requested` (awaiting the candidate), `accepted` (awaiting review), `declined`,
`rejected`, `active`, `returned` or `cancelled`, guarded by
`ck_lan_tournament_substitutions_status`; `source` is `request` or
`admin_direct`, guarded by `ck_lan_tournament_substitutions_source`.
`outgoing_was_captain` (`NOT NULL DEFAULT FALSE`) and `candidate_previous_team_id`
snapshot the captaincy of the outgoing member and the team the candidate left,
so a return can restore both. The consent step is `candidate_responded_at` and
`decline_reason`, the review is `reviewed_by`, `reviewed_at` and
`review_reason`, the return is `returned_by`, `returned_at` and `return_reason`.
Six FKs are named `fk_lan_tournament_substitutions_<column>`:
`tournament_id` references `lan_tournaments`, and `outgoing_user_id`,
`candidate_user_id`, `requested_by`, `reviewed_by` and `returned_by` reference
`users`. `team_id`, `outgoing_participant_id`, `candidate_previous_team_id` and
`substitute_participant_id` have no FK on purpose: a team of a restarted
tournament can be hard-deleted, and a substitution that names it must not block
that. The partial unique index `uq_lan_tournament_substitutions_open_slot`
allows one `requested`, `accepted` or `active` substitution per outgoing
participant and any number of closed ones. The indexes
`ix_lan_tournament_substitutions_tournament_id`, `..._team_id` and
`..._candidate_user_id` serve the lookups per tournament, team and candidate.
All timestamps are `TIMESTAMP WITH TIME ZONE`. The table carries its
constraints inline, so a re-run leaves an existing table untouched. The dbmodel
twin `DbTournamentSubstitution` names every constraint and index the same, so
`create_all()` already builds the table on a fresh schema. Apply after 028
(027 is retired; see 039).

Verify after applying:

```sql
SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint
WHERE conrelid = 'lan_tournament_substitutions'::regclass
ORDER BY conname;

SELECT indexname, indexdef FROM pg_indexes
WHERE tablename = 'lan_tournament_substitutions'
ORDER BY indexname;
```

The first query must return the primary key, six `fk_` constraints and two
`ck_` constraints (`status`, `source`). The second must return the primary key
index, the partial unique index `uq_lan_tournament_substitutions_open_slot`
with `WHERE (status = ANY (ARRAY['requested'::text, 'accepted'::text,
'active'::text]))`, and the three plain indexes `ix_lan_tournament_substitutions_*`.

**Rollback:** `rollback_029.sql` drops the table. Every substitution is lost,
open and closed, with its consent and review history. The participants and
teams the substitutions already changed are kept, and so are the audit log
entries of the substitution events (they have no FK to the table). An `active`
substitution can no longer be returned through the application afterwards.

Deployment requires human approval: apply 029 (and any rollback) on the target
database yourself, after a backup. It is a schema change; the application
does not apply it.

### 030_add_coin_system.sql

Adds the coin system: three new tables and coin columns on two existing ones.
`lan_tournament_party_coin_settings` holds one row per party (`party_id TEXT`,
no FK): `enabled` (`NOT NULL DEFAULT FALSE`), `default_coins` (`DEFAULT 0`,
`ck_lan_tournament_party_coin_settings_default_coins` allows 0 to 10000),
`revision`, `updated_at` and the nullable `updated_by`
(`fk_lan_tournament_party_coin_settings_updated_by`). `lan_tournament_coin_accounts`
holds the adjustment of one user in one party under the composite primary key
`pk_lan_tournament_coin_accounts (party_id, user_id)`;
`ck_lan_tournament_coin_accounts_adjustment` allows -10000 to 10000 and
`fk_lan_tournament_coin_accounts_user_id` names the user FK.
`lan_tournament_coin_adjustments` is the history of every change: `delta`
(never 0, `ck_lan_tournament_coin_adjustments_delta`), `reason`, `user_id` and
`initiator_id` (`fk_lan_tournament_coin_adjustments_user_id` and `..._initiator_id`)
and `created_at`, with the index `ix_lan_tournament_coin_adjustments_party_user
(party_id, user_id)`. `party_id` carries no FK in any of the three tables.
`lan_tournaments.coin_cost` is `INTEGER NOT NULL DEFAULT 0` with
`ck_lan_tournaments_coin_cost_range` (0 to 10000). `lan_tournament_participants`
gets `coin_cost_bound` (`NOT NULL DEFAULT 0`,
`ck_lan_tournament_participants_coin_cost_bound` keeps it non-negative) and the
nullable `coin_overbooked_at`, `coin_overbooked_by`
(`fk_lan_tournament_participants_coin_overbooked_by`, a FK to `users`) and
`coin_overbook_reason`. All timestamps (`updated_at`, `created_at`,
`coin_overbooked_at`) are `TIMESTAMP WITH TIME ZONE`. Existing rows get the
defaults (`0`/`NULL`), so no new check can reject them. The new tables carry
their constraints inline and the columns use `ADD COLUMN IF NOT EXISTS`;
PostgreSQL has no `ADD CONSTRAINT IF NOT EXISTS`, so the three constraints added
to the existing tables are guarded by a `pg_constraint` lookup scoped to the
table. A re-run is a no-op and keeps every value. The dbmodel twins in
`dbmodels/tournament.py`, `dbmodels/participant.py` and `dbmodels/coin.py` name
every constraint and index the same, so `create_all()` already builds the
schema on a fresh database. Apply after 029 (027 is retired; see 039).

The two `ALTER TABLE` statements take an `ACCESS EXCLUSIVE` lock on
`lan_tournaments` and `lan_tournament_participants` until the transaction ends,
and the FK and CHECK adds scan the participants table. The script creates the
tables first and alters last (tournament before participants, the order of the
application's writers) and sets `lock_timeout = '5s'`, so a blocked `ALTER`
fails instead of queueing behind running writers. Apply it outside a running
tournament, when no match or roster change is in flight.

Verify after applying:

```sql
SELECT table_name, column_name, data_type, is_nullable, column_default
FROM information_schema.columns
WHERE table_schema = current_schema()
  AND ((table_name = 'lan_tournaments' AND column_name = 'coin_cost')
    OR (table_name = 'lan_tournament_participants'
        AND column_name IN ('coin_cost_bound', 'coin_overbooked_at',
                            'coin_overbooked_by', 'coin_overbook_reason')))
ORDER BY table_name, column_name;

SELECT conrelid::regclass AS table_name, conname,
       pg_get_constraintdef(oid)
FROM pg_constraint
WHERE conrelid IN ('lan_tournament_party_coin_settings'::regclass,
                   'lan_tournament_coin_accounts'::regclass,
                   'lan_tournament_coin_adjustments'::regclass)
   OR conname IN ('ck_lan_tournaments_coin_cost_range',
                  'fk_lan_tournament_participants_coin_overbooked_by',
                  'ck_lan_tournament_participants_coin_cost_bound')
ORDER BY 1, 2;

SELECT indexname, indexdef FROM pg_indexes
WHERE tablename = 'lan_tournament_coin_adjustments'
ORDER BY indexname;
```

The first query must return five rows: `coin_cost` with default `0`, and the four
participant columns with `coin_cost_bound` `NOT NULL` default `0` and
`coin_overbooked_at` of type `timestamp with time zone`. The second must return
the primary key and the `fk_` and `ck_` constraints of the three new tables
(`..._pkey` for the settings and the adjustments, `pk_lan_tournament_coin_accounts`
for the accounts) plus the three constraints added to the existing tables. The
third must return the primary key index and
`ix_lan_tournament_coin_adjustments_party_user` on `(party_id, user_id)`.

**Rollback:** `rollback_030.sql` drops the three tables, then the added
constraints and columns. Every coin setting, account, adjustment and
bound-coin snapshot is lost, and so are the overbook records. The tournaments
and participants themselves are kept, and so are the audit rows of the coin
events in `lan_tournament_log_entries` (they have no FK to the coin tables).
Run the rollback only after the application no longer reads the coin columns.

Deployment requires human approval: apply 030 (and any rollback) on the target
database yourself, after a backup. It is a schema change; the application
does not apply it.

### 031_add_tournament_editor.sql

Adds the storage of the tournament editor. `lan_tournaments.details` is a
nullable JSONB column for information-only settings; it is NULL or a JSON
object (`ck_lan_tournaments_details_object`), and existing rows stay NULL.

`lan_tournament_templates` holds the templates (`name`, `form_values`,
`image_id`, `created_at`, `creator_id`). All parties of all brands share them;
`brand_id` is the brand where a template was created.
`lan_tournament_drafts` holds the unfinished editor runs of a party (`kind` is
`TOURNAMENT` or `TEMPLATE`, `title`, `form_values`, `step`, `image_id`,
`version DEFAULT 1`, `created_at`, `creator_id`, `updated_at`,
`updated_by_id`). `form_values` must be a JSON object. Deleting an image
empties `image_id` (`ON DELETE SET NULL`). The indexes are
`ix_lan_tournament_templates_brand_id` and `ix_lan_tournament_drafts_party_id`.

The script is idempotent and `dbmodels/` names every constraint and index the
same, so `create_all()` already builds the objects on a fresh schema. Apply
after 030 (it needs `lan_tournament_images` from 018) and before the code that
selects `details` is deployed.

**Rollback:** `rollback_031.sql` drops the constraint, the `details` column and
both tables. Every template, draft and stored detail is lost. Tournaments and
images are kept. Run the rollback only after the application no longer reads
the column. Its tables reference `lan_tournament_images`, so run it before
`rollback_018.sql`.

Deployment requires human approval: apply 031 (and any rollback) on the target
database yourself, after a backup. It is a schema change; the application
does not apply it.

### 032_add_schedule_and_checkin.sql

Adds the storage of the planned sign-up and check-in actions and of the
tournament check-in.

`lan_tournament_scheduled_actions` (`id`, `tournament_id`, `kind`, `due_at`,
`done_at`, `outcome`) holds one open action per tournament and kind
(`uq_lan_tournament_scheduled_actions_open`, partial on `done_at IS NULL`).
`done_at` and `outcome` are set together. Unlike the convention above, the
foreign key to `lan_tournaments` is `ON DELETE CASCADE`: the rows are only a
plan and go with their tournament.

`lan_tournament_participants` gets the nullable columns `checked_in_at` and
`checked_in_by` (a user). Both are NULL or both are set
(`ck_lan_tournament_participants_checked_in`). Existing rows stay NULL.

The script is idempotent and `dbmodels/` names every constraint and index the
same, so `create_all()` already builds the objects on a fresh schema. Apply
after 031 and before the code that selects the check-in columns is deployed.

**Deploy order:**

1. Back up the database.
2. Apply 032.
3. Before the new code goes live, check the stored tournaments with open or
   closed registration. Late sign-up, "on-site only" and the check-in mode act
   at once after the deploy, without a save.
4. Before the new code goes live, run `SHOW timezone;` as the application's
   database user. If it is not UTC, sign-up times stored before are shifted.
   Look at them first: the no-show removal compares them with the end of the
   check-in.
5. Deploy the new code.
6. Restart the application and the worker together. An old worker cannot run
   the jobs that the new application queues.
7. Run the mail setup of each brand again, at once. A reminder that is due
   before that is recorded as done but sends no mail.
8. Save each tournament with future times once. Only a save plans the actions;
   the admin page of such a tournament shows a notice until then.

**Rollback:** `rollback_032.sql` drops the table, the two columns and their
constraints. Every planned action and check-in is lost. Run the rollback only
after the application no longer reads the columns.

Deployment requires human approval: apply 032 (and any rollback) on the target
database yourself, after a backup. It is a schema change; the application
does not apply it.

### 033_add_coin_movements.sql

Adds `lan_tournament_coin_movements`, the history of the coins that
tournaments took from users and gave back (`party_id`, `user_id`,
`participant_id`, `tournament_id`, `tournament_name`, `kind`, `delta`,
`occurred_at`). `delta` is the change of the free coins. Only `user_id` has a
foreign key, so the rows outlive their tournament.

The table starts empty. The first write in the tournament module adds the
coins that are bound then, dated with their sign-up. Coins that were returned
before are not in the history.

The script is idempotent and `dbmodels/` names every constraint and index the
same, so `create_all()` already builds the objects on a fresh schema. Apply
after 030 and before the new code is deployed: the coin page reads the table.

**Rollback:** `rollback_033.sql` drops the table and with it the history. Run
it only after the application no longer reads the table.

Deployment requires human approval: apply 033 (and any rollback) on the target
database yourself, after a backup.

### 034_add_team_waitlist_and_search.sql

Adds `team_id` to `lan_tournament_waitlist_entries` (the entry of a waiting
team), the tables `lan_tournament_team_search_posts` and
`lan_tournament_team_invitations`, and the coin movement kind `WAITLISTED`.
`uq_lan_tournament_waitlist_entries_open_user` now ignores team entries.

Constraints and indexes, which `dbmodels/` must name the same:

- waitlist: `fk_lan_tournament_waitlist_entries_team_id` (cascade),
  `uq_lan_tournament_waitlist_entries_open_user`,
  `uq_lan_tournament_waitlist_entries_open_team`
- posts: `pk_lan_tournament_team_search_posts`,
  `fk_lan_tournament_team_search_posts_tournament_id`,
  `fk_lan_tournament_team_search_posts_user_id`,
  `fk_lan_tournament_team_search_posts_team_id`,
  `ck_lan_tournament_team_search_posts_one_subject`,
  `uq_lan_tournament_team_search_posts_user`,
  `uq_lan_tournament_team_search_posts_team`
- invitations: `pk_lan_tournament_team_invitations`,
  `fk_lan_tournament_team_invitations_tournament_id`,
  `fk_lan_tournament_team_invitations_team_id`,
  `fk_lan_tournament_team_invitations_user_id`,
  `fk_lan_tournament_team_invitations_invited_by`,
  `ck_lan_tournament_team_invitations_status`,
  `ck_lan_tournament_team_invitations_closed_pair`,
  `uq_lan_tournament_team_invitations_open_or_declined`,
  `ix_lan_tournament_team_invitations_open_user`
- coin movements: `ck_lan_tournament_coin_movements_kind`

Unlike most of this module, the foreign keys to the tournament and the team
cascade (`ON DELETE CASCADE`).

The script is idempotent. Apply after 028 and 033 and before the new code is
deployed.

**Rollback:** `rollback_034.sql` refuses to run while a team waits. It drops
the posts, the invitations and the closed team entries, and turns `WAITLISTED`
coin movements into `LEFT`. The old code does not know waiting teams: it counts
them as regular teams and puts them into the bracket, above the team limit. So
go back in this order:

1. In the admin app, remove or promote all waiting teams.
2. Stop the web application and the worker.
3. Roll back the code.
4. Run `rollback_034.sql`, then start the web application and the worker.

Deployment requires human approval: apply 034 (and any rollback) on the target
database yourself, after a backup.

### 035_allow_log_entries_without_tournament.sql

Drops `NOT NULL` from `lan_tournament_log_entries.tournament_id`. Creating and
deleting a template (`template-created`, `template-deleted`) and changing the
coin settings of a party (`coin-settings-changed`) write audit entries without
a tournament. The retention purge removes them like all other entries.

The script is idempotent. Apply after 013 and before the new code is deployed:
without it, these three actions fail. The old code runs on the new schema.

**Rollback:** `rollback_035.sql` refuses to run while entries without a
tournament exist. Roll back the code first. Then save a copy of the rows
(`SELECT * FROM lan_tournament_log_entries WHERE tournament_id IS NULL;`),
delete them, and run the script. You can also leave the column nullable.

Deployment requires human approval: apply 035 (and any rollback) on the target
database yourself, after a backup.

### 036_match_rulings.sql

Adds `lan_tournament_match_rulings` (the dispute of a result and the decisions of
an orga), `lan_tournament_disqualifications`,
`lan_tournament_load_party_thresholds` and the nullable column
`lan_tournament_matches.confirmed_at`. There is no backfill: a match that was
confirmed before 036 keeps `NULL`.

Constraints and indexes, which `dbmodels/` must name the same:

- rulings: `pk_lan_tournament_match_rulings`,
  `fk_lan_tournament_match_rulings_tournament_id` (cascade),
  `fk_lan_tournament_match_rulings_match_id` (cascade),
  `fk_lan_tournament_match_rulings_created_by`,
  `ck_lan_tournament_match_rulings_kind`,
  `ck_lan_tournament_match_rulings_resolution`,
  `uq_lan_tournament_match_rulings_open_dispute`,
  `uq_lan_tournament_match_rulings_active_decision`,
  `ix_lan_tournament_match_rulings_tournament_kind_closed`
- disqualifications: `pk_lan_tournament_disqualifications`,
  `fk_lan_tournament_disqualifications_tournament_id` (cascade),
  `fk_lan_tournament_disqualifications_user_id`,
  `uq_lan_tournament_disqualifications_active`
- load thresholds: `pk_lan_tournament_load_party_thresholds`,
  `ck_lan_tournament_load_party_thresholds_yellow_min`,
  `ck_lan_tournament_load_party_thresholds_order`,
  `ck_lan_tournament_load_party_thresholds_red_max`

**Deletion rules:**

- Deleting a tournament deletes its rulings and disqualifications in the
  database.
- Deleting a match deletes its rulings in the database. A disqualification
  stays: its `match_id` is a snapshot without a foreign key.
- The subject of a ruling (`subject_participant_id`, `subject_team_id`,
  `subject_name`) is a snapshot without a foreign key.
- The load thresholds have no foreign key to the party.

The script is idempotent. **Apply 036 before the new code is deployed**: without
`confirmed_at`, every match query of the new code fails. The old code runs on
the new schema.

**Expected output** after applying, on PostgreSQL 15:

```sql
SELECT data_type, is_nullable
FROM information_schema.columns
WHERE table_name = 'lan_tournament_matches' AND column_name = 'confirmed_at';
-- timestamp without time zone | YES

SELECT conname, contype
FROM pg_constraint
WHERE conrelid IN (
        'lan_tournament_match_rulings'::regclass,
        'lan_tournament_disqualifications'::regclass,
        'lan_tournament_load_party_thresholds'::regclass)
    AND contype <> 'n'  -- PostgreSQL 18 also lists NOT NULL here
ORDER BY conname;
-- ck_lan_tournament_load_party_thresholds_order      | c
-- ck_lan_tournament_load_party_thresholds_red_max    | c
-- ck_lan_tournament_load_party_thresholds_yellow_min | c
-- ck_lan_tournament_match_rulings_kind               | c
-- ck_lan_tournament_match_rulings_resolution         | c
-- fk_lan_tournament_disqualifications_tournament_id  | f
-- fk_lan_tournament_disqualifications_user_id        | f
-- fk_lan_tournament_match_rulings_created_by         | f
-- fk_lan_tournament_match_rulings_match_id           | f
-- fk_lan_tournament_match_rulings_tournament_id      | f
-- pk_lan_tournament_disqualifications                | p
-- pk_lan_tournament_load_party_thresholds            | p
-- pk_lan_tournament_match_rulings                    | p

SELECT indexname
FROM pg_indexes
WHERE tablename IN (
        'lan_tournament_match_rulings',
        'lan_tournament_disqualifications',
        'lan_tournament_load_party_thresholds')
ORDER BY indexname;
-- ix_lan_tournament_match_rulings_tournament_kind_closed
-- pk_lan_tournament_disqualifications
-- pk_lan_tournament_load_party_thresholds
-- pk_lan_tournament_match_rulings
-- uq_lan_tournament_disqualifications_active
-- uq_lan_tournament_match_rulings_active_decision
-- uq_lan_tournament_match_rulings_open_dispute
```

**Rollback:** `rollback_036.sql` refuses to run while a dispute is open. It drops
the three tables and the column, so all rulings, disqualifications, load
thresholds and confirmation times are lost. The audit log entries stay. The old
code does not know disqualifications: a disqualified player can join again. Go
back in this order:

1. In the app, close all open disputes.
2. Stop the web application and the worker.
3. Roll back the code.
4. Run `rollback_036.sql`, then start the web application and the worker.

Deployment requires human approval: apply 036 (and any rollback) on the target
database yourself, after a backup.

### 037_add_match_reporting_side.sql

Adds the nullable column `lan_tournament_matches.reported_by_side_id` (`UUID`,
no foreign key): the team or participant the confirming user played for. There
is no backfill. For a result confirmed before 037 the column is `NULL`, and the
side is inferred from the current membership of the confirming user, as before.
A `NULL` also stands for a confirmer who does not play in the match.

The script is idempotent. **Apply 037 before the new code is deployed**: without
the column, every match query of the new code fails. The old code runs on the
new schema.

**Expected output** after applying:

```sql
SELECT data_type, is_nullable
FROM information_schema.columns
WHERE table_name = 'lan_tournament_matches'
    AND column_name = 'reported_by_side_id';
-- uuid | YES
```

**Rollback:** roll back the code first, then run `rollback_037.sql`. The stored
sides are lost.

Deployment requires human approval: apply 037 (and any rollback) on the target
database yourself, after a backup.

### 038_projector_screens.sql

Adds the table `lan_tournament_projector_screens`: the named projector screens
of a party and their settings. `party_id`, the tournament IDs and `updated_by`
are stored without foreign keys. The slug is unique per party, and so is the
name, ignoring case. No existing table changes.

The script is idempotent. **Apply 038 before the new code is deployed**: without
the table, the projector screens and their settings pages fail. The old code
runs on the new schema.

**Expected output** after applying:

```sql
SELECT indexname
FROM pg_indexes
WHERE tablename = 'lan_tournament_projector_screens'
ORDER BY indexname;
-- lan_tournament_projector_screens_pkey
-- uq_lan_tournament_projector_screens_name
-- uq_lan_tournament_projector_screens_slug
```

**Rollback:** roll back the code first, then run `rollback_038.sql`. The screens
and their settings are lost.

Deployment requires human approval: apply 038 (and any rollback) on the target
database yourself, after a backup.

### 039_add_tmt2_match_automation.sql

Adds the five tables of the TMT2 connector, all with the prefix
`lan_tournament_tmt2_`: `party_settings` (mode, address, token and simulator
settings of a party), `health` (last observed condition), `sessions` (one per
match and pairing), `events` (connector log) and `sim_matches` (matches of the
built-in simulator). Party, tournament, match, contestant and user IDs are
stored without foreign keys. At most one session of a match is not `CLOSED`
(`uq_lan_tournament_tmt2_sessions_open`). No existing table changes.

The number 027 is retired: its script belonged to an earlier TMT2 design that
was never applied anywhere, and it must not be reused.

The script is idempotent. **Apply 039 before the new code is deployed**: the
connector needs the tables. The old code runs on the new schema.

**Expected output** after applying:

```sql
SELECT table_name
FROM information_schema.tables
WHERE table_name LIKE 'lan_tournament_tmt2_%'
ORDER BY table_name;
-- lan_tournament_tmt2_events
-- lan_tournament_tmt2_health
-- lan_tournament_tmt2_party_settings
-- lan_tournament_tmt2_sessions
-- lan_tournament_tmt2_sim_matches
```

**Rollback:** roll back the code first, then run `rollback_039.sql`. The
settings with the token, the sessions and the log are lost. Matches that run on
TMT2 stay there and must be ended in TMT2.

Deployment requires human approval: apply 039 (and any rollback) on the target
database yourself, after a backup.

## Pre-Application Checklist

Before applying any migration, complete these steps:

### 1. Create Database Backup

**Docker deployment:**
```bash
docker compose exec -T db pg_dump -U byceps byceps | gzip > backup-$(date +%Y%m%d-%H%M%S).sql.gz
```

**Native deployment:**
```bash
pg_dump -U byceps -h localhost byceps | gzip > backup-$(date +%Y%m%d-%H%M%S).sql.gz
```

Store backups in a safe location with sufficient retention period.

### 2. Verify Prerequisites

- PostgreSQL version 13 or higher
- Sufficient disk space (check with `df -h`)
- Database user has CREATE TABLE permissions
- No active user sessions during migration (coordinate maintenance window)

### 3. Stop Application Services

**Docker:**
```bash
docker compose stop web worker
```

**Native:**
```bash
systemctl stop byceps-web byceps-worker
```

Leave database running - only stop application services.

## Application Instructions

### Docker Deployment

Apply migration:
```bash
docker compose exec -T db psql -U byceps byceps < \
  byceps/services/lan_tournament/migrations/001_create_lan_tournament_schema.sql
```

Expected output:
```
BEGIN
CREATE TABLE
CREATE INDEX
...
COMMIT
```

### Native Deployment

Apply migration:
```bash
psql -U byceps -h localhost byceps < \
  /opt/byceps/byceps/services/lan_tournament/migrations/001_create_lan_tournament_schema.sql
```

### Post-Application Steps

1. Verify migration success (see Verification Queries below)
2. Restart application services
3. Monitor application logs for errors
4. Test tournament functionality in staging/development first

## Verification Queries

After applying migration, verify schema was created correctly:

### Verify All Tables Exist

```sql
SELECT table_name
FROM information_schema.tables
WHERE table_name LIKE 'lan_tournament%'
ORDER BY table_name;
```

Expected output: 6 tables
- `lan_tournament_match_comments`
- `lan_tournament_match_contestants`
- `lan_tournament_matches`
- `lan_tournament_participants`
- `lan_tournament_teams`
- `lan_tournaments`

### Verify Indexes

```sql
SELECT indexname
FROM pg_indexes
WHERE tablename LIKE 'lan_tournament%'
ORDER BY indexname;
```

Expected output: 7 indexes
- `ix_lan_tournament_match_comments_match_id`
- `ix_lan_tournament_match_contestants_match_id`
- `ix_lan_tournament_matches_tournament_id`
- `ix_lan_tournament_participants_tournament_id`
- `ix_lan_tournament_participants_user_id`
- `ix_lan_tournament_teams_tournament_id`
- `ix_lan_tournaments_party_id`

### Verify Constraints

```sql
SELECT conname, contype
FROM pg_constraint
WHERE conname LIKE '%lan_tournament%'
ORDER BY conname;
```

Expected constraint types:
- `c` = CHECK constraints (11 validation rules)
- `f` = Foreign key constraints (9 relationships)
- `p` = Primary key constraints (6 tables)
- `u` = UNIQUE constraints (3 uniqueness rules)

### Verify No CASCADE Behaviors

```sql
SELECT
    tc.table_name,
    kcu.column_name,
    ccu.table_name AS foreign_table_name,
    rc.delete_rule
FROM information_schema.table_constraints AS tc
JOIN information_schema.key_column_usage AS kcu
  ON tc.constraint_name = kcu.constraint_name
JOIN information_schema.constraint_column_usage AS ccu
  ON ccu.constraint_name = tc.constraint_name
JOIN information_schema.referential_constraints AS rc
  ON rc.constraint_name = tc.constraint_name
WHERE tc.constraint_type = 'FOREIGN KEY'
  AND tc.table_name LIKE 'lan_tournament%'
ORDER BY tc.table_name, kcu.column_name;
```

**Expected** (with all scripts up to 039 applied): `delete_rule` is `NO ACTION` for every row except these.

| table_name | column_name | foreign_table_name | delete_rule |
|------------|-------------|--------------------|-------------|
| `lan_tournament_disqualifications` | `tournament_id` | `lan_tournaments` | `CASCADE` |
| `lan_tournament_drafts` | `image_id` | `lan_tournament_images` | `SET NULL` |
| `lan_tournament_match_rulings` | `match_id` | `lan_tournament_matches` | `CASCADE` |
| `lan_tournament_match_rulings` | `tournament_id` | `lan_tournaments` | `CASCADE` |
| `lan_tournament_scheduled_actions` | `tournament_id` | `lan_tournaments` | `CASCADE` |
| `lan_tournament_team_invitations` | `team_id` | `lan_tournament_teams` | `CASCADE` |
| `lan_tournament_team_invitations` | `tournament_id` | `lan_tournaments` | `CASCADE` |
| `lan_tournament_team_search_posts` | `team_id` | `lan_tournament_teams` | `CASCADE` |
| `lan_tournament_team_search_posts` | `tournament_id` | `lan_tournaments` | `CASCADE` |
| `lan_tournament_templates` | `image_id` | `lan_tournament_images` | `SET NULL` |
| `lan_tournament_waitlist_entries` | `team_id` | `lan_tournament_teams` | `CASCADE` |

Any other `CASCADE` or `SET NULL` row is unexpected.

## Rollback Procedure

If migration causes issues, you can rollback:

### Option 1: Restore from Backup (Recommended)

```bash
# Docker
gunzip < backup-YYYYMMDD-HHMMSS.sql.gz | docker compose exec -T db psql -U byceps byceps

# Native
gunzip < backup-YYYYMMDD-HHMMSS.sql.gz | psql -U byceps -h localhost byceps
```

### Option 2: Use Rollback Script

⚠️ **WARNING: This deletes all tournament data!**

```bash
# Docker
docker compose exec -T db psql -U byceps byceps < \
  byceps/services/lan_tournament/migrations/rollback_001.sql

# Native
psql -U byceps -h localhost byceps < \
  /opt/byceps/byceps/services/lan_tournament/migrations/rollback_001.sql
```

After rollback:
1. Verify tables were dropped
2. Investigate migration failure
3. Fix issues before re-applying

## Troubleshooting

### ERROR: relation already exists

**Cause:** Migration was partially applied or tables exist from previous attempt.

**Solution:** Migration is idempotent - safe to run again. The `IF NOT EXISTS` clauses prevent errors.

### ERROR: duplicate key violates unique constraint

**Cause:** Attempting to add UNIQUE constraint when duplicate data exists.

**Solution for 002 (if applying separately):**
```sql
-- Find duplicates before adding constraint
SELECT tournament_id, name, COUNT(*)
FROM lan_tournament_teams
GROUP BY tournament_id, name
HAVING COUNT(*) > 1;
```

Clean up duplicates before applying constraint.

### ERROR: foreign key violation

**Cause:** Referenced table or row doesn't exist.

**Solution:** Ensure parent tables exist:
- `parties` table must exist before creating tournaments
- `users` table must exist before creating teams/participants

### ERROR: permission denied

**Cause:** Database user lacks CREATE TABLE permission.

**Solution:**
```sql
GRANT CREATE ON SCHEMA public TO byceps;
```

### ERROR: disk full

**Cause:** Insufficient disk space for tables/indexes.

**Solution:**
- Free up disk space
- Check available space: `df -h`
- Consider moving to larger volume

### Transaction Aborted

**Cause:** Any error in migration causes full rollback due to `BEGIN;...COMMIT;` wrapper.

**Solution:**
- Check error message for specific issue
- Fix underlying problem
- Re-run migration (idempotent design handles this)

## Migration Testing

**Always test migrations in development environment first:**

1. Create test database from production backup
2. Apply migration to test database
3. Verify schema with queries above
4. Test application functionality
5. Measure migration time for scheduling production window
6. Document any issues encountered

## References

- **Deployment Guide:** `/workspace/ai_docs/deployment-guide.md` (lines 414-421)
- **Service Implementation:** `/workspace/byceps/services/lan_tournament/`
- **CASCADE Tests:** `/workspace/tests/unit/services/lan_tournament/test_tournament_deletion.py`
- **Database Models:** `/workspace/byceps/services/lan_tournament/dbmodels/`

## Support

For migration issues:
1. Check application logs: `docker compose logs -f` or `journalctl -u byceps-web`
2. Verify database connectivity
3. Review this troubleshooting section
4. Consult deployment guide for general procedures
