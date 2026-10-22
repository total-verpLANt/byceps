-- =================================================================
-- Migration 028: Add tournament waitlist entries
-- =================================================================
-- Date: 2026-10-20
-- Description: Creates lan_tournament_waitlist_entries, the queue of
--   users waiting for a free slot of a full LAN tournament (PRD F-07).
--   An entry stays in the table after it is closed, so the history of
--   who waited, who was promoted and who left survives.
--
-- Shape notes:
--   - UUID primary key (application-generated uuid7), unnamed, so
--     PostgreSQL names it lan_tournament_waitlist_entries_pkey
--   - FK to lan_tournaments.id and FK to users.id for the waiting
--     user; closed_by and prioritized_by are nullable FKs to users.id
--   - created_at, closed_at, prioritized_at and last_skipped_at are
--     TIMESTAMP WITH TIME ZONE, as the dbmodel writes aware datetimes
--   - an entry is open while closed_at IS NULL. close_reason is
--     'promoted', 'left', 'removed', 'joined' or 'expired' (the
--     tournament started or was cancelled while the entry was open);
--     ck_lan_tournament_waitlist_entries_closed_pair makes closed_at
--     and close_reason both NULL or both set
--   - prioritized_at and prioritized_by record the move of an open
--     entry to the head of the queue by an admin or an orga; both NULL
--     or both set (ck_lan_tournament_waitlist_entries_prioritized_pair)
--   - last_skip_reason and last_skipped_at dedupe the notification
--     that an eligible entry was skipped during a promotion; both NULL
--     or both set (ck_lan_tournament_waitlist_entries_skip_pair)
--   - uq_lan_tournament_waitlist_entries_open_user is a partial unique
--     index: a user has at most one open entry per tournament, and any
--     number of closed ones
--   - ix_lan_tournament_waitlist_entries_open is a partial index on
--     the open entries in queue order (tournament_id, created_at, id),
--     the lookup of every promotion
--
-- BYCEPS convention: NO CASCADE behaviors. Entries are removed
-- explicitly at the application service layer.
--
-- Idempotent: IF NOT EXISTS on the table and both indexes; the table
-- carries all constraints inline, so an existing table is left
-- untouched.
-- Transaction-wrapped.
-- Rollback: rollback_028.sql
-- =================================================================

BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS lan_tournament_waitlist_entries (
    id               UUID                     NOT NULL,
    tournament_id    UUID                     NOT NULL,
    user_id          UUID                     NOT NULL,
    created_at       TIMESTAMP WITH TIME ZONE NOT NULL,
    closed_at        TIMESTAMP WITH TIME ZONE NULL,
    close_reason     TEXT                     NULL,
    closed_by        UUID                     NULL,
    prioritized_at   TIMESTAMP WITH TIME ZONE NULL,
    prioritized_by   UUID                     NULL,
    last_skip_reason TEXT                     NULL,
    last_skipped_at  TIMESTAMP WITH TIME ZONE NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_lan_tournament_waitlist_entries_tournament_id
        FOREIGN KEY (tournament_id) REFERENCES lan_tournaments (id),
    CONSTRAINT fk_lan_tournament_waitlist_entries_user_id
        FOREIGN KEY (user_id) REFERENCES users (id),
    CONSTRAINT fk_lan_tournament_waitlist_entries_closed_by
        FOREIGN KEY (closed_by) REFERENCES users (id),
    CONSTRAINT fk_lan_tournament_waitlist_entries_prioritized_by
        FOREIGN KEY (prioritized_by) REFERENCES users (id),
    CONSTRAINT ck_lan_tournament_waitlist_entries_close_reason
        CHECK (close_reason IN
            ('promoted', 'left', 'removed', 'joined', 'expired')),
    CONSTRAINT ck_lan_tournament_waitlist_entries_closed_pair
        CHECK ((closed_at IS NULL) = (close_reason IS NULL)),
    CONSTRAINT ck_lan_tournament_waitlist_entries_prioritized_pair
        CHECK ((prioritized_at IS NULL) = (prioritized_by IS NULL)),
    CONSTRAINT ck_lan_tournament_waitlist_entries_skip_pair
        CHECK ((last_skip_reason IS NULL) = (last_skipped_at IS NULL))
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_lan_tournament_waitlist_entries_open_user
    ON lan_tournament_waitlist_entries (tournament_id, user_id)
    WHERE closed_at IS NULL;

CREATE INDEX IF NOT EXISTS ix_lan_tournament_waitlist_entries_open
    ON lan_tournament_waitlist_entries (tournament_id, created_at, id)
    WHERE closed_at IS NULL;

COMMIT;
