-- Reverse migration 037: drop the reporting side of a match result.
--
-- Irreversible: the stored sides are lost.
--
-- Run it only after the application no longer uses the column.

BEGIN;
SET LOCAL lock_timeout = '5s';

ALTER TABLE lan_tournament_matches
    DROP COLUMN IF EXISTS reported_by_side_id;

COMMIT;
