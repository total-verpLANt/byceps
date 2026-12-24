-- Reverse migration 032: drop the planned actions and the check-in.
--
-- Irreversible: every planned and finished action is lost, and so is the
-- check-in state of every participant. The tournaments and participants
-- are kept.
--
-- Run it only after the application no longer reads the check-in columns:
-- the code that ships with 032 selects them.

BEGIN;
SET LOCAL lock_timeout = '5s';

DROP TABLE IF EXISTS lan_tournament_scheduled_actions;

ALTER TABLE lan_tournament_participants
    DROP CONSTRAINT IF EXISTS ck_lan_tournament_participants_checked_in,
    DROP CONSTRAINT IF EXISTS fk_lan_tournament_participants_checked_in_by,
    DROP COLUMN IF EXISTS checked_in_at,
    DROP COLUMN IF EXISTS checked_in_by;

COMMIT;
