-- Reverse migration 035: require a tournament for every log entry again.
--
-- Refuses to run while entries without a tournament exist: they are audit
-- history. Roll back the code first, so that no new ones are written, save a
-- copy of these rows, then delete them.

BEGIN;
SET LOCAL lock_timeout = '5s';

DO $$
BEGIN
    LOCK TABLE lan_tournament_log_entries IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (
        SELECT 1 FROM lan_tournament_log_entries
        WHERE tournament_id IS NULL
    ) THEN
        RAISE EXCEPTION
            'rollback 035 refused: entries without a tournament exist';
    END IF;
END
$$;

ALTER TABLE lan_tournament_log_entries
    ALTER COLUMN tournament_id SET NOT NULL;

COMMIT;
