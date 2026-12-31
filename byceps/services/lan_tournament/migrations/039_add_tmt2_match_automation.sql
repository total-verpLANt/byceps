-- =================================================================
-- Migration 039: Add the TMT2 match automation
-- =================================================================
-- Date: 2026-12-30
-- Description: Adds the tables of the TMT2 connector: the settings and
--   the health values of a party, the server sessions of matches, the
--   connector log and the matches of the built-in simulator.
--
-- Shape notes:
--   - party_id, tournament_id, match_id, session_id, the contestant IDs,
--     bot_user_id and updated_by are snapshots without foreign keys
--   - access_token and server_password are secrets and never leave the
--     server side, webhook_token_hash holds only a digest
--   - at most one session of a match is not CLOSED
--     (uq_lan_tournament_tmt2_sessions_open)
--   - a party in mode TMT2 needs an address and a token
--   - timestamps are naive TIMESTAMP (UTC), as in the dbmodels
--   - no existing table changes; 027 is retired and stays unused
--
-- Idempotent: IF NOT EXISTS on the tables and indexes.
-- Apply before the new code is deployed.
-- Transaction-wrapped.
-- Rollback: rollback_039.sql
-- =================================================================

BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS lan_tournament_tmt2_party_settings (
    party_id TEXT NOT NULL,
    mode TEXT NOT NULL,
    base_url TEXT,
    access_token TEXT,
    webhook_base_url TEXT,
    log_address TEXT,
    bot_user_id UUID NOT NULL,
    sim_answer TEXT NOT NULL DEFAULT 'NORMAL',
    sim_server_count INTEGER NOT NULL DEFAULT 2,
    sim_auto BOOLEAN NOT NULL DEFAULT false,
    revision INTEGER NOT NULL DEFAULT 1,
    updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    updated_by UUID NOT NULL,
    PRIMARY KEY (party_id),
    CONSTRAINT ck_lan_tournament_tmt2_party_settings_mode
        CHECK (mode IN ('TMT2', 'SIMULATOR')),
    CONSTRAINT ck_lan_tournament_tmt2_party_settings_sim_answer
        CHECK (sim_answer IN ('NORMAL', 'UNREACHABLE', 'TOKEN_REFUSED',
            'SERVER_SILENT')),
    CONSTRAINT ck_lan_tournament_tmt2_party_settings_sim_server_count
        CHECK (sim_server_count BETWEEN 0 AND 32),
    CONSTRAINT ck_lan_tournament_tmt2_party_settings_connection
        CHECK (mode <> 'TMT2'
            OR (base_url IS NOT NULL AND access_token IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS lan_tournament_tmt2_health (
    party_id TEXT NOT NULL,
    last_contact_at TIMESTAMP WITHOUT TIME ZONE,
    last_duration_ms INTEGER,
    last_error_at TIMESTAMP WITHOUT TIME ZONE,
    last_error TEXT,
    token_ok BOOLEAN,
    token_checked_at TIMESTAMP WITHOUT TIME ZONE,
    servers_total INTEGER,
    servers_free INTEGER,
    servers_disabled INTEGER,
    webhook_at TIMESTAMP WITHOUT TIME ZONE,
    tick_at TIMESTAMP WITHOUT TIME ZONE,
    tick_due_at TIMESTAMP WITHOUT TIME ZONE,
    PRIMARY KEY (party_id)
);

CREATE TABLE IF NOT EXISTS lan_tournament_tmt2_sessions (
    id UUID NOT NULL,
    party_id TEXT NOT NULL,
    tournament_id UUID NOT NULL,
    match_id UUID NOT NULL,
    pairing_generation INTEGER NOT NULL,
    contestant_a_id UUID NOT NULL,
    contestant_b_id UUID NOT NULL,
    mode TEXT NOT NULL,
    state TEXT NOT NULL,
    problem TEXT,
    revision INTEGER NOT NULL DEFAULT 1,
    best_of INTEGER NOT NULL,
    map_pool JSONB NOT NULL,
    start_side TEXT NOT NULL,
    steps JSONB NOT NULL DEFAULT '[]'::jsonb,
    step_deadline TIMESTAMP WITHOUT TIME ZONE,
    confirmed_at_a TIMESTAMP WITHOUT TIME ZONE,
    confirmed_at_b TIMESTAMP WITHOUT TIME ZONE,
    ready_check_since TIMESTAMP WITHOUT TIME ZONE,
    alerted_at TIMESTAMP WITHOUT TIME ZONE,
    queued_at TIMESTAMP WITHOUT TIME ZONE,
    webhook_token_hash TEXT,
    tmt_match_id TEXT,
    server_ip TEXT,
    server_port INTEGER,
    server_password TEXT,
    assigned_at TIMESTAMP WITHOUT TIME ZONE,
    live_at TIMESTAMP WITHOUT TIME ZONE,
    polled_at TIMESTAMP WITHOUT TIME ZONE,
    maps JSONB NOT NULL DEFAULT '[]'::jsonb,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TIMESTAMP WITHOUT TIME ZONE,
    last_error TEXT,
    release_pending BOOLEAN NOT NULL DEFAULT false,
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    closed_reason TEXT,
    PRIMARY KEY (id),
    CONSTRAINT ck_lan_tournament_tmt2_sessions_state
        CHECK (state IN ('VETO', 'READY_CHECK', 'WAITING', 'ASSIGNED',
            'LIVE', 'FINISHED', 'CLOSED', 'FAILED', 'NEEDS_ORGA')),
    CONSTRAINT ck_lan_tournament_tmt2_sessions_problem
        CHECK (problem IS NULL OR problem IN (
            'NO_SERVER', 'SIDE_NOT_READY', 'UNCLEAR_RESULT', 'STOPPED',
            'ALREADY_DECIDED', 'LOCKED', 'REFUSED')),
    CONSTRAINT ck_lan_tournament_tmt2_sessions_port
        CHECK (server_port IS NULL OR server_port BETWEEN 1 AND 65535),
    CONSTRAINT ck_lan_tournament_tmt2_sessions_assigned
        CHECK (state NOT IN ('ASSIGNED', 'LIVE')
            OR (tmt_match_id IS NOT NULL
                AND server_ip IS NOT NULL
                AND server_port IS NOT NULL))
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_lan_tournament_tmt2_sessions_open
    ON lan_tournament_tmt2_sessions (match_id)
    WHERE state <> 'CLOSED';

CREATE INDEX IF NOT EXISTS ix_lan_tournament_tmt2_sessions_party_state
    ON lan_tournament_tmt2_sessions (party_id, state, queued_at);

CREATE INDEX IF NOT EXISTS ix_lan_tournament_tmt2_sessions_tournament
    ON lan_tournament_tmt2_sessions (tournament_id);

CREATE TABLE IF NOT EXISTS lan_tournament_tmt2_events (
    id UUID NOT NULL,
    party_id TEXT NOT NULL,
    session_id UUID,
    match_id UUID,
    occurred_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    kind TEXT NOT NULL,
    is_error BOOLEAN NOT NULL DEFAULT false,
    message TEXT NOT NULL,
    duration_ms INTEGER,
    PRIMARY KEY (id)
);

CREATE INDEX IF NOT EXISTS ix_lan_tournament_tmt2_events_party_time
    ON lan_tournament_tmt2_events (party_id, occurred_at DESC);

CREATE TABLE IF NOT EXISTS lan_tournament_tmt2_sim_matches (
    id UUID NOT NULL,
    party_id TEXT NOT NULL,
    passthrough TEXT NOT NULL,
    payload_maps JSONB NOT NULL,
    team_a_name TEXT NOT NULL,
    team_b_name TEXT NOT NULL,
    port INTEGER NOT NULL,
    state TEXT NOT NULL,
    is_stopped BOOLEAN NOT NULL DEFAULT false,
    maps JSONB NOT NULL DEFAULT '[]'::jsonb,
    auto_next_at TIMESTAMP WITHOUT TIME ZONE,
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    PRIMARY KEY (id)
);

COMMIT;
