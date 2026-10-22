-- Reverse migration 030: drop the coin system.
--
-- Irreversible: every lan_tournament_party_coin_settings,
-- lan_tournament_coin_accounts and lan_tournament_coin_adjustments row is
-- lost (the settings of every party, every granted adjustment and the
-- adjustment history), and so are lan_tournaments.coin_cost and the
-- participant columns coin_cost_bound, coin_overbooked_at,
-- coin_overbooked_by and coin_overbook_reason (the bound-coin snapshots and
-- the overbook records). The tournaments and participants themselves are
-- kept, and so are the lan_tournament_log_entries rows of the coin events:
-- they carry no FK to these tables and stay as audit history.
--
-- Run it only after the application no longer reads the coin columns: the
-- code that ships with 030 selects them.

BEGIN;
SET LOCAL lock_timeout = '5s';

-- Tournament first, then participants: the order of the application's
-- writers.
ALTER TABLE lan_tournaments
    DROP CONSTRAINT IF EXISTS ck_lan_tournaments_coin_cost_range,
    DROP COLUMN IF EXISTS coin_cost;

ALTER TABLE lan_tournament_participants
    DROP CONSTRAINT IF EXISTS ck_lan_tournament_participants_coin_cost_bound,
    DROP CONSTRAINT IF EXISTS fk_lan_tournament_participants_coin_overbooked_by,
    DROP COLUMN IF EXISTS coin_overbook_reason,
    DROP COLUMN IF EXISTS coin_overbooked_by,
    DROP COLUMN IF EXISTS coin_overbooked_at,
    DROP COLUMN IF EXISTS coin_cost_bound;

DROP TABLE IF EXISTS lan_tournament_coin_adjustments;
DROP TABLE IF EXISTS lan_tournament_coin_accounts;
DROP TABLE IF EXISTS lan_tournament_party_coin_settings;

COMMIT;
