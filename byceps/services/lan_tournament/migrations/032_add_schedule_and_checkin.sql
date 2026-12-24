-- =================================================================
-- Migration 032: Add planned actions and the tournament check-in
-- =================================================================
-- Date: 2026-12-24
-- Description: Creates the table of the planned sign-up and check-in
--   actions and adds the check-in state to the participants.
--
-- Shape notes:
--   - lan_tournament_scheduled_actions: kind is one of the five names
--     in ck_lan_tournament_scheduled_actions_kind; done_at and outcome
--     are set together (ck_lan_tournament_scheduled_actions_done);
--     uq_lan_tournament_scheduled_actions_open allows one open action
--     per tournament and kind
--   - deleting a tournament deletes its actions (ON DELETE CASCADE)
--   - lan_tournament_participants.checked_in_at / checked_in_by: both
--     NULL or both set (ck_lan_tournament_participants_checked_in).
--     Existing rows stay NULL
--
-- Idempotent: IF NOT EXISTS on the table, index and columns. PostgreSQL
-- has no ADD CONSTRAINT IF NOT EXISTS, so the constraints added to
-- lan_tournament_participants are guarded by pg_constraint lookups that
-- are scoped to their relation.
-- Transaction-wrapped. lan_tournament_participants is altered last, so
-- its ACCESS EXCLUSIVE lock is held for the shortest time; a blocked
-- statement fails after 5 seconds.
-- Rollback: rollback_032.sql
-- =================================================================

BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS lan_tournament_scheduled_actions (
    id            UUID                     NOT NULL,
    tournament_id UUID                     NOT NULL,
    kind          TEXT                     NOT NULL,
    due_at        TIMESTAMP WITH TIME ZONE NOT NULL,
    done_at       TIMESTAMP WITH TIME ZONE NULL,
    outcome       TEXT                     NULL,
    CONSTRAINT pk_lan_tournament_scheduled_actions PRIMARY KEY (id),
    CONSTRAINT fk_lan_tournament_scheduled_actions_tournament_id
        FOREIGN KEY (tournament_id) REFERENCES lan_tournaments (id)
        ON DELETE CASCADE,
    CONSTRAINT ck_lan_tournament_scheduled_actions_kind
        CHECK (kind IN (
            'OPEN_REGISTRATION', 'CLOSE_REGISTRATION', 'REMIND_CHECKIN',
            'CLOSE_CHECKIN', 'REMIND_START')),
    CONSTRAINT ck_lan_tournament_scheduled_actions_done
        CHECK ((done_at IS NULL) = (outcome IS NULL))
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_lan_tournament_scheduled_actions_open
    ON lan_tournament_scheduled_actions (tournament_id, kind)
    WHERE done_at IS NULL;

ALTER TABLE lan_tournament_participants
    ADD COLUMN IF NOT EXISTS checked_in_at TIMESTAMP WITH TIME ZONE NULL,
    ADD COLUMN IF NOT EXISTS checked_in_by UUID NULL;

DO $migration$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = to_regclass('lan_tournament_participants')
          AND conname = 'fk_lan_tournament_participants_checked_in_by'
    ) THEN
        ALTER TABLE lan_tournament_participants
            ADD CONSTRAINT fk_lan_tournament_participants_checked_in_by
            FOREIGN KEY (checked_in_by) REFERENCES users (id);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = to_regclass('lan_tournament_participants')
          AND conname = 'ck_lan_tournament_participants_checked_in'
    ) THEN
        ALTER TABLE lan_tournament_participants
            ADD CONSTRAINT ck_lan_tournament_participants_checked_in
            CHECK ((checked_in_at IS NULL) = (checked_in_by IS NULL));
    END IF;
END;
$migration$;

COMMIT;
