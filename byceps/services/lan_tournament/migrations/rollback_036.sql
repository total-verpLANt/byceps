-- Reverse migration 036: drop rulings, disqualifications and load limits.
--
-- Refuses to run while a dispute is open: close all disputes first.
--
-- Irreversible: all rulings, all disqualifications, the load thresholds and
-- matches.confirmed_at are lost. The audit log entries stay.
--
-- Run it only after the application no longer uses the new objects.

BEGIN;
SET LOCAL lock_timeout = '5s';

DO $$
BEGIN
    IF to_regclass('lan_tournament_match_rulings') IS NOT NULL THEN
        LOCK TABLE lan_tournament_match_rulings IN ACCESS EXCLUSIVE MODE;
        IF EXISTS (
            SELECT 1 FROM lan_tournament_match_rulings
            WHERE kind = 'dispute' AND closed_at IS NULL
        ) THEN
            RAISE EXCEPTION
                'rollback 036 refused: an open dispute exists';
        END IF;
    END IF;
END
$$;

DROP TABLE IF EXISTS lan_tournament_match_rulings;
DROP TABLE IF EXISTS lan_tournament_disqualifications;
DROP TABLE IF EXISTS lan_tournament_load_party_thresholds;

ALTER TABLE lan_tournament_matches
    DROP COLUMN IF EXISTS confirmed_at;

COMMIT;
