-- =================================================================
-- Migration 030: Add the tournament coin system
-- =================================================================
-- Date: 2026-10-21
-- Description: Creates the three coin tables (per-party settings,
--   per-user adjustment accounts, the adjustment history) and adds the
--   coin columns to lan_tournaments and lan_tournament_participants
--   (PRD F-08B). A user's coins are a per-party budget; a tournament
--   costs coins to join. Bound coins and elimination state are never
--   stored: they stay derived from the participant rows.
--
-- Shape notes:
--   - lan_tournament_party_coin_settings: one row per party, keyed by
--     party_id TEXT with NO FK (as in the dashboard thresholds table).
--     enabled is FALSE until an admin turns the coins on;
--     default_coins is the budget every user starts with
--     (ck_lan_tournament_party_coin_settings_default_coins: 0 to
--     10000). revision counts the changes; updated_by is the nullable
--     FK (fk_lan_tournament_party_coin_settings_updated_by) to users.id
--   - lan_tournament_coin_accounts: the orga-granted adjustment of one
--     user in one party, composite primary key (party_id, user_id)
--     named pk_lan_tournament_coin_accounts, party_id with NO FK,
--     user_id an FK to users.id
--     (fk_lan_tournament_coin_accounts_user_id), adjustment between
--     -10000 and 10000 (ck_lan_tournament_coin_accounts_adjustment)
--   - lan_tournament_coin_adjustments: the history of every change of
--     an account; UUID primary key (application-generated uuid7),
--     unnamed, so PostgreSQL names it
--     lan_tournament_coin_adjustments_pkey; party_id with NO FK;
--     user_id and initiator_id are FKs to users.id
--     (fk_lan_tournament_coin_adjustments_user_id and _initiator_id);
--     delta is never 0 (ck_lan_tournament_coin_adjustments_delta);
--     ix_lan_tournament_coin_adjustments_party_user serves the lookup
--     per party and user
--   - lan_tournaments.coin_cost: what joining costs, NOT NULL DEFAULT
--     0, between 0 and 10000 (ck_lan_tournaments_coin_cost_range)
--   - lan_tournament_participants: coin_cost_bound snapshots the cost
--     the participant holds (NOT NULL DEFAULT 0, never negative,
--     ck_lan_tournament_participants_coin_cost_bound);
--     coin_overbooked_at, coin_overbooked_by and coin_overbook_reason
--     record an admin overbook, all nullable;
--     coin_overbooked_by is an FK to users.id
--     (fk_lan_tournament_participants_coin_overbooked_by)
--   - created_at, updated_at and coin_overbooked_at are TIMESTAMP WITH
--     TIME ZONE, as the dbmodels write aware datetimes
--   - every existing tournament gets coin_cost 0 and every existing
--     participant coin_cost_bound 0, so no existing row can violate a
--     new check
--
-- BYCEPS convention: NO CASCADE behaviors. Coin rows are removed
-- explicitly at the application service layer.
--
-- Idempotent: IF NOT EXISTS on the three tables, the index and every
-- added column; the new tables carry their constraints inline.
-- PostgreSQL has no ADD CONSTRAINT IF NOT EXISTS, so the three
-- constraints added to the existing tables are guarded by a
-- pg_constraint lookup that is scoped to its relation.
-- Transaction-wrapped. The tables are created first and the two hot
-- tables are altered last, tournament first and participants second
-- (the order of the application's writers), so the ACCESS EXCLUSIVE
-- locks of the ALTERs are held for the shortest time. Apply outside a
-- running tournament; a blocked ALTER fails after 5 seconds instead of
-- queueing behind the writers.
-- Rollback: rollback_030.sql
-- =================================================================

BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS lan_tournament_party_coin_settings (
    party_id      TEXT                     NOT NULL,
    enabled       BOOLEAN                  NOT NULL DEFAULT FALSE,
    default_coins INTEGER                  NOT NULL DEFAULT 0,
    revision      INTEGER                  NOT NULL DEFAULT 0,
    updated_at    TIMESTAMP WITH TIME ZONE NOT NULL,
    updated_by    UUID                     NULL,
    PRIMARY KEY (party_id),
    CONSTRAINT fk_lan_tournament_party_coin_settings_updated_by
        FOREIGN KEY (updated_by) REFERENCES users (id),
    CONSTRAINT ck_lan_tournament_party_coin_settings_default_coins
        CHECK (default_coins BETWEEN 0 AND 10000)
);

CREATE TABLE IF NOT EXISTS lan_tournament_coin_accounts (
    party_id   TEXT    NOT NULL,
    user_id    UUID    NOT NULL,
    adjustment INTEGER NOT NULL DEFAULT 0,
    CONSTRAINT pk_lan_tournament_coin_accounts
        PRIMARY KEY (party_id, user_id),
    CONSTRAINT fk_lan_tournament_coin_accounts_user_id
        FOREIGN KEY (user_id) REFERENCES users (id),
    CONSTRAINT ck_lan_tournament_coin_accounts_adjustment
        CHECK (adjustment BETWEEN -10000 AND 10000)
);

CREATE TABLE IF NOT EXISTS lan_tournament_coin_adjustments (
    id           UUID                     NOT NULL,
    party_id     TEXT                     NOT NULL,
    user_id      UUID                     NOT NULL,
    delta        INTEGER                  NOT NULL,
    reason       TEXT                     NOT NULL,
    initiator_id UUID                     NOT NULL,
    created_at   TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_lan_tournament_coin_adjustments_user_id
        FOREIGN KEY (user_id) REFERENCES users (id),
    CONSTRAINT fk_lan_tournament_coin_adjustments_initiator_id
        FOREIGN KEY (initiator_id) REFERENCES users (id),
    CONSTRAINT ck_lan_tournament_coin_adjustments_delta
        CHECK (delta <> 0)
);

CREATE INDEX IF NOT EXISTS ix_lan_tournament_coin_adjustments_party_user
    ON lan_tournament_coin_adjustments (party_id, user_id);

-- Tournament first, then participants: the order of the application's
-- writers.
ALTER TABLE lan_tournaments
    ADD COLUMN IF NOT EXISTS coin_cost INTEGER NOT NULL DEFAULT 0;

ALTER TABLE lan_tournament_participants
    ADD COLUMN IF NOT EXISTS coin_cost_bound INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS coin_overbooked_at TIMESTAMP WITH TIME ZONE NULL,
    ADD COLUMN IF NOT EXISTS coin_overbooked_by UUID NULL,
    ADD COLUMN IF NOT EXISTS coin_overbook_reason TEXT NULL;

DO $migration$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = to_regclass('lan_tournaments')
          AND conname = 'ck_lan_tournaments_coin_cost_range'
    ) THEN
        ALTER TABLE lan_tournaments
            ADD CONSTRAINT ck_lan_tournaments_coin_cost_range
            CHECK (coin_cost BETWEEN 0 AND 10000);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = to_regclass('lan_tournament_participants')
          AND conname = 'fk_lan_tournament_participants_coin_overbooked_by'
    ) THEN
        ALTER TABLE lan_tournament_participants
            ADD CONSTRAINT fk_lan_tournament_participants_coin_overbooked_by
            FOREIGN KEY (coin_overbooked_by) REFERENCES users (id);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = to_regclass('lan_tournament_participants')
          AND conname = 'ck_lan_tournament_participants_coin_cost_bound'
    ) THEN
        ALTER TABLE lan_tournament_participants
            ADD CONSTRAINT ck_lan_tournament_participants_coin_cost_bound
            CHECK (coin_cost_bound >= 0);
    END IF;
END;
$migration$;

COMMIT;
