-- =================================================================
-- Migration 034: Add the team waitlist and the team search
-- =================================================================
-- Date: 2026-12-25
-- Description: Lets a whole team wait for a free team slot, and adds the
--   team search with its posts and the invitations to a team.
--
-- Shape notes:
--   - lan_tournament_waitlist_entries.team_id: set for the entry of a
--     waiting team (fk_lan_tournament_waitlist_entries_team_id, ON DELETE
--     CASCADE). uq_lan_tournament_waitlist_entries_open_user now ignores
--     team entries; uq_lan_tournament_waitlist_entries_open_team allows
--     one open entry per team
--   - lan_tournament_team_search_posts: a player who looks for a team
--     (user_id) or a team that looks for players (team_id), exactly one
--     of both (ck_lan_tournament_team_search_posts_one_subject), one
--     post per player and tournament and one per team
--   - lan_tournament_team_invitations: an invitation is closed exactly
--     when its status is not 'open'. A player has at most one open or
--     declined invitation per team
--   - the foreign keys to the tournament and the team cascade, those to
--     users do not
--   - ck_lan_tournament_coin_movements_kind also allows 'WAITLISTED'
--
-- Idempotent: IF NOT EXISTS on the column, tables and indexes. The
-- foreign key, the open-user index and the kind CHECK are dropped and
-- created again.
-- Apply after 028 and 033.
-- Transaction-wrapped.
-- Rollback: rollback_034.sql
-- =================================================================

BEGIN;
SET LOCAL lock_timeout = '5s';

ALTER TABLE lan_tournament_waitlist_entries
    ADD COLUMN IF NOT EXISTS team_id UUID;

ALTER TABLE lan_tournament_waitlist_entries
    DROP CONSTRAINT IF EXISTS fk_lan_tournament_waitlist_entries_team_id,
    ADD CONSTRAINT fk_lan_tournament_waitlist_entries_team_id
        FOREIGN KEY (team_id) REFERENCES lan_tournament_teams (id)
        ON DELETE CASCADE;

DROP INDEX IF EXISTS uq_lan_tournament_waitlist_entries_open_user;

CREATE UNIQUE INDEX uq_lan_tournament_waitlist_entries_open_user
    ON lan_tournament_waitlist_entries (tournament_id, user_id)
    WHERE closed_at IS NULL AND team_id IS NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_lan_tournament_waitlist_entries_open_team
    ON lan_tournament_waitlist_entries (team_id)
    WHERE closed_at IS NULL AND team_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS lan_tournament_team_search_posts (
    id            UUID                     NOT NULL,
    tournament_id UUID                     NOT NULL,
    user_id       UUID                     NULL,
    team_id       UUID                     NULL,
    note          TEXT                     NOT NULL,
    created_at    TIMESTAMP WITH TIME ZONE NOT NULL,
    CONSTRAINT pk_lan_tournament_team_search_posts PRIMARY KEY (id),
    CONSTRAINT fk_lan_tournament_team_search_posts_tournament_id
        FOREIGN KEY (tournament_id) REFERENCES lan_tournaments (id)
        ON DELETE CASCADE,
    CONSTRAINT fk_lan_tournament_team_search_posts_user_id
        FOREIGN KEY (user_id) REFERENCES users (id),
    CONSTRAINT fk_lan_tournament_team_search_posts_team_id
        FOREIGN KEY (team_id) REFERENCES lan_tournament_teams (id)
        ON DELETE CASCADE,
    CONSTRAINT ck_lan_tournament_team_search_posts_one_subject
        CHECK ((user_id IS NULL) <> (team_id IS NULL))
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_lan_tournament_team_search_posts_user
    ON lan_tournament_team_search_posts (tournament_id, user_id)
    WHERE user_id IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_lan_tournament_team_search_posts_team
    ON lan_tournament_team_search_posts (team_id)
    WHERE team_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS lan_tournament_team_invitations (
    id            UUID                     NOT NULL,
    tournament_id UUID                     NOT NULL,
    team_id       UUID                     NOT NULL,
    user_id       UUID                     NOT NULL,
    invited_by    UUID                     NOT NULL,
    status        TEXT                     NOT NULL,
    created_at    TIMESTAMP WITH TIME ZONE NOT NULL,
    closed_at     TIMESTAMP WITH TIME ZONE NULL,
    CONSTRAINT pk_lan_tournament_team_invitations PRIMARY KEY (id),
    CONSTRAINT fk_lan_tournament_team_invitations_tournament_id
        FOREIGN KEY (tournament_id) REFERENCES lan_tournaments (id)
        ON DELETE CASCADE,
    CONSTRAINT fk_lan_tournament_team_invitations_team_id
        FOREIGN KEY (team_id) REFERENCES lan_tournament_teams (id)
        ON DELETE CASCADE,
    CONSTRAINT fk_lan_tournament_team_invitations_user_id
        FOREIGN KEY (user_id) REFERENCES users (id),
    CONSTRAINT fk_lan_tournament_team_invitations_invited_by
        FOREIGN KEY (invited_by) REFERENCES users (id),
    CONSTRAINT ck_lan_tournament_team_invitations_status
        CHECK (status IN
            ('open', 'accepted', 'declined', 'withdrawn', 'expired')),
    CONSTRAINT ck_lan_tournament_team_invitations_closed_pair
        CHECK ((status = 'open') = (closed_at IS NULL))
);

CREATE UNIQUE INDEX IF NOT EXISTS
    uq_lan_tournament_team_invitations_open_or_declined
    ON lan_tournament_team_invitations (team_id, user_id)
    WHERE status IN ('open', 'declined');

CREATE INDEX IF NOT EXISTS ix_lan_tournament_team_invitations_open_user
    ON lan_tournament_team_invitations (user_id)
    WHERE status = 'open';

ALTER TABLE lan_tournament_coin_movements
    DROP CONSTRAINT IF EXISTS ck_lan_tournament_coin_movements_kind,
    ADD CONSTRAINT ck_lan_tournament_coin_movements_kind
        CHECK (kind IN (
            'BOUND', 'COST_CHANGED', 'ELIMINATED', 'LEFT',
            'TOURNAMENT_ENDED', 'TOURNAMENT_DELETED', 'WAITLISTED'));

COMMIT;
