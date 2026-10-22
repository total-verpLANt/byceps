-- Reverse migration 029: drop the tournament substitutions table.
--
-- Irreversible: every lan_tournament_substitutions row is lost (open and
-- closed substitutions, consent and review history, the captaincy and
-- team snapshots). The participants and teams the substitutions already
-- changed are not touched, so an 'active' substitution can no longer be
-- returned through the application after this runs. Neither are the
-- lan_tournament_log_entries rows of the substitution events: they carry
-- no FK to the table and stay as audit history.

BEGIN;
SET LOCAL lock_timeout = '5s';

DROP TABLE IF EXISTS lan_tournament_substitutions;

COMMIT;
