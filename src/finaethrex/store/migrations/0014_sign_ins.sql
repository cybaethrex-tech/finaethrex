-- 0014: the sign-in record (owner, 9 Dec 2026). Every sign-in to the dashboard and
-- every refusal, with its time, the account's username and the result: who signed in
-- is part of the decision log. Never a password, a code or a key. The username is kept
-- only when it names an account (an unknown one may be a password typed into the wrong
-- box), so it is NULL for an unknown username and for the shared token. Append-only.
-- Only attempts whose details were checked: a locked address or the global slowdown
-- refuses without checking and is not recorded, so the table grows no faster than those
-- limits allow (about 16,000 rows a day at most).

CREATE TABLE sign_ins (
    id        INTEGER PRIMARY KEY,
    at        TEXT NOT NULL CHECK (typeof(at) = 'text' AND at GLOB
              '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00'),
    username  TEXT CHECK (username IS NULL OR (typeof(username) = 'text'
              AND length(username) BETWEEN 1 AND 64
              AND username NOT GLOB '*[^a-z0-9._-]*'
              AND substr(username, 1, 1) GLOB '[a-z0-9]')),
    result    TEXT NOT NULL CHECK (result IN ('signed_in', 'refused', 'account_locked'))
);

CREATE INDEX sign_ins_at ON sign_ins (at, id);

CREATE TRIGGER sign_ins_no_update BEFORE UPDATE ON sign_ins
BEGIN SELECT RAISE(ABORT, 'sign_ins: append-only, UPDATE is not allowed'); END;

CREATE TRIGGER sign_ins_no_delete BEFORE DELETE ON sign_ins
BEGIN SELECT RAISE(ABORT, 'sign_ins: append-only, DELETE is not allowed'); END;
