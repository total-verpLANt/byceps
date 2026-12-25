-- Reverse migration 033: drop the coin movements.
--
-- Irreversible: the history of spent and returned coins is lost. The bound
-- coins, the balances and the adjustments are kept.
--
-- Run it only after the application no longer reads the table: the code that
-- ships with 033 shows it on the coin page.

BEGIN;
SET LOCAL lock_timeout = '5s';

DROP TABLE IF EXISTS lan_tournament_coin_movements;

COMMIT;
