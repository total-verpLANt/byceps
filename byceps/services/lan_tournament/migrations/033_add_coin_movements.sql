-- =================================================================
-- Migration 033: Add the coin movements
-- =================================================================
-- Date: 2026-12-25
-- Description: Creates the history of the coins that tournaments took
--   from users and gave back. The bound coins themselves stay derived
--   from the participant rows.
--
-- Shape notes:
--   - lan_tournament_coin_movements: delta is the change of the free
--     coins, never 0 (ck_lan_tournament_coin_movements_delta); kind is
--     one of the six names in ck_lan_tournament_coin_movements_kind
--   - party_id, tournament_id and participant_id have NO FK: the rows
--     outlive the tournament. tournament_name is a snapshot. user_id is
--     an FK to users.id (fk_lan_tournament_coin_movements_user_id)
--   - the table starts empty; the application adds the coins that are
--     bound at that time with its first write
--
-- Idempotent: IF NOT EXISTS on the table and the index. No existing
-- table is changed.
-- Rollback: rollback_033.sql
-- =================================================================

BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS lan_tournament_coin_movements (
    id              UUID                     NOT NULL,
    party_id        TEXT                     NOT NULL,
    user_id         UUID                     NOT NULL,
    participant_id  UUID                     NOT NULL,
    tournament_id   UUID                     NOT NULL,
    tournament_name TEXT                     NOT NULL,
    kind            TEXT                     NOT NULL,
    delta           INTEGER                  NOT NULL,
    occurred_at     TIMESTAMP WITH TIME ZONE NOT NULL,
    CONSTRAINT pk_lan_tournament_coin_movements PRIMARY KEY (id),
    CONSTRAINT fk_lan_tournament_coin_movements_user_id
        FOREIGN KEY (user_id) REFERENCES users (id),
    CONSTRAINT ck_lan_tournament_coin_movements_delta CHECK (delta <> 0),
    CONSTRAINT ck_lan_tournament_coin_movements_kind
        CHECK (kind IN (
            'BOUND', 'COST_CHANGED', 'ELIMINATED', 'LEFT',
            'TOURNAMENT_ENDED', 'TOURNAMENT_DELETED'))
);

CREATE INDEX IF NOT EXISTS ix_lan_tournament_coin_movements_party_occurred_at
    ON lan_tournament_coin_movements (party_id, occurred_at);

COMMIT;
