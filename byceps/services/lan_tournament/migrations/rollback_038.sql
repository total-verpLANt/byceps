-- Reverse migration 038: drop the projector screens.
--
-- Irreversible: the screens and their settings are lost.
--
-- Run it only after the application no longer uses the table.

BEGIN;
SET LOCAL lock_timeout = '5s';

DROP TABLE IF EXISTS lan_tournament_projector_screens;

COMMIT;
