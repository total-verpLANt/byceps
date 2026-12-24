-- Reverse migration 031: drop the tournament editor storage.
--
-- Irreversible: every lan_tournament_templates and
-- lan_tournament_drafts row is lost, and so is lan_tournaments.details of
-- every tournament. The tournaments and the uploaded images are kept.
--
-- Run it only after the application no longer reads the details column: the
-- code that ships with 031 selects it.

BEGIN;
SET LOCAL lock_timeout = '5s';

ALTER TABLE lan_tournaments
    DROP CONSTRAINT IF EXISTS ck_lan_tournaments_details_object,
    DROP COLUMN IF EXISTS details;

DROP TABLE IF EXISTS lan_tournament_drafts;
DROP TABLE IF EXISTS lan_tournament_templates;

COMMIT;
