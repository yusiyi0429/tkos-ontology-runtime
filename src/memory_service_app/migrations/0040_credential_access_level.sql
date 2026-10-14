-- 0040: credential access level (#161, #159 R2).
--
-- A credential is either full ('full', every existing row) or read-only
-- ('read').  Authentication carries the level into the auth context and every
-- write entry refuses a read-only credential before idempotent replay, so a
-- read-only credential cannot fetch a receipt that a full credential of the
-- same principal committed.  Role assignments, activation policies and every
-- protocol's effective rules are unchanged; the level only narrows what one
-- credential may do.  Rotation keeps the level of the credential it replaces.
ALTER TABLE gov_credentials
    ADD COLUMN access_level text NOT NULL DEFAULT 'full',
    ADD CONSTRAINT ck_gov_credential_access_level CHECK (access_level IN ('full', 'read'));
