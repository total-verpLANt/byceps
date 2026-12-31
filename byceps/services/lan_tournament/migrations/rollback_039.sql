-- Reverse migration 039: drop the tables of the TMT2 connector.
--
-- Irreversible: the settings with the access token, the server sessions,
-- the connector log and the simulator matches are lost. Matches that run
-- on TMT2 are not deleted there.
--
-- Run it only after the application no longer uses the tables.

BEGIN;
SET LOCAL lock_timeout = '5s';

DROP TABLE IF EXISTS lan_tournament_tmt2_sim_matches;
DROP TABLE IF EXISTS lan_tournament_tmt2_events;
DROP TABLE IF EXISTS lan_tournament_tmt2_sessions;
DROP TABLE IF EXISTS lan_tournament_tmt2_health;
DROP TABLE IF EXISTS lan_tournament_tmt2_party_settings;

COMMIT;
