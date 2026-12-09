-- 0015: the sign-in record also keeps invites and self-setup (owner, 9 Dec 2026):
-- invited (finaethrex-accounts invite), setup_started (a temporary password worked),
-- setup_completed (the person chose a password and key; the account awaits the owner's
-- enable) and setup_refused. SQLite cannot change a CHECK in place, so the append-only
-- table is copied into a new one with the wider rule, every row kept with its id, and
-- the index and append-only triggers made again. The migration runs in one transaction:
-- all of it happens, or none.

CREATE TABLE sign_ins_0015 (
    id        INTEGER PRIMARY KEY,
    at        TEXT NOT NULL CHECK (typeof(at) = 'text' AND at GLOB
              '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00'),
    username  TEXT CHECK (username IS NULL OR (typeof(username) = 'text'
              AND length(username) BETWEEN 1 AND 64
              AND username NOT GLOB '*[^a-z0-9._-]*'
              AND substr(username, 1, 1) GLOB '[a-z0-9]')),
    result    TEXT NOT NULL CHECK (result IN ('signed_in', 'refused', 'account_locked',
              'invited', 'setup_started', 'setup_completed', 'setup_refused'))
);

INSERT INTO sign_ins_0015 (id, at, username, result)
    SELECT id, at, username, result FROM sign_ins ORDER BY id;

-- DROP TABLE fires no DELETE trigger; the old triggers and index go with the table.
DROP TABLE sign_ins;
ALTER TABLE sign_ins_0015 RENAME TO sign_ins;

CREATE INDEX sign_ins_at ON sign_ins (at, id);

CREATE TRIGGER sign_ins_no_update BEFORE UPDATE ON sign_ins
BEGIN SELECT RAISE(ABORT, 'sign_ins: append-only, UPDATE is not allowed'); END;

CREATE TRIGGER sign_ins_no_delete BEFORE DELETE ON sign_ins
BEGIN SELECT RAISE(ABORT, 'sign_ins: append-only, DELETE is not allowed'); END;
