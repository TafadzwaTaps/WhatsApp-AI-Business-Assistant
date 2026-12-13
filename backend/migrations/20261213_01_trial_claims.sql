-- P0 lifecycle: one free trial per identity (used only when TRIAL_REUSE_CHECK is on).
-- ADDITIVE and OPTIONAL. NOT APPLIED. The application works without this table.
-- business_id has no foreign key on purpose: a claim must survive account deletion/purge.
-- Stores HMAC-SHA256 hashes only, never the email or phone number.
-- Rollback: DROP TABLE IF EXISTS public.trial_claims;
CREATE TABLE IF NOT EXISTS public.trial_claims (
    id            BIGSERIAL PRIMARY KEY,
    identity_type TEXT        NOT NULL,
    identity_hash TEXT        NOT NULL,
    business_id   BIGINT      NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (identity_type, identity_hash)
);
-- Backend (service role) only: RLS on with no policies.
ALTER TABLE public.trial_claims ENABLE ROW LEVEL SECURITY;
