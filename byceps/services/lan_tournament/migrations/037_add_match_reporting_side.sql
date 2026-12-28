-- =================================================================
-- Migration 037: Add the reporting side of a match result
-- =================================================================
-- Date: 2026-12-28
-- Description: Stores which side the confirming user played for, so that
--   the other side can still dispute after the reporter has left the team.
--
-- Shape notes:
--   - lan_tournament_matches.reported_by_side_id: team or participant ID,
--     a snapshot without a foreign key. NULL if the confirmer does not play
--     in the match, and for walkovers, byes and free-for-all matches
--   - no backfill: for a NULL of an older result, the side is inferred from
--     the current membership of the confirming user, as before
--
-- Idempotent: IF NOT EXISTS on the column.
-- Apply before the new code is deployed.
-- Transaction-wrapped.
-- Rollback: rollback_037.sql
-- =================================================================

BEGIN;
SET LOCAL lock_timeout = '5s';

ALTER TABLE lan_tournament_matches
    ADD COLUMN IF NOT EXISTS reported_by_side_id UUID NULL;

COMMIT;
