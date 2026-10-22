-- Reverse migration 028: drop the tournament waitlist entries table.
--
-- Irreversible: every lan_tournament_waitlist_entries row is lost (open
-- and closed entries, promotion history, move-to-head records). The
-- participants already promoted from the waitlist are not touched, and
-- neither are the lan_tournament_log_entries rows of the waitlist
-- events: they carry no FK to the table and stay as audit history.

BEGIN;
SET LOCAL lock_timeout = '5s';

DROP TABLE IF EXISTS lan_tournament_waitlist_entries;

COMMIT;
