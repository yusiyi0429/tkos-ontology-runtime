-- #196: sampled credential usage and explicit issuance provenance.
-- NULL means unobserved/unspecified, including every pre-migration credential.
-- No history or recipient is inferred. Existing credential RLS and grants apply.
ALTER TABLE gov_credentials
    ADD COLUMN last_used_at timestamptz,
    ADD COLUMN last_used_client text,
    ADD COLUMN issued_to text,
    ADD COLUMN purpose text,
    ADD CONSTRAINT ck_gov_credential_client CHECK (length(last_used_client) BETWEEN 1 AND 256),
    ADD CONSTRAINT ck_gov_credential_recipient CHECK (
        issued_to = btrim(issued_to) AND length(issued_to) BETWEEN 1 AND 200
    ),
    ADD CONSTRAINT ck_gov_credential_purpose CHECK (
        purpose = btrim(purpose) AND length(purpose) BETWEEN 1 AND 500
    );
