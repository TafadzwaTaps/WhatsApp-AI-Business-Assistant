-- Internal customer notes: fixes handoff notes that were reported saved but never stored.
-- ADDITIVE. NOT APPLIED. Apply to staging first. Until it exists, saving a note returns 503
-- ("not available yet") instead of a false success, and the notes list is empty.
-- Assumes public.businesses(id) and public.customers(id) are integer keys (check with
-- backend/sql/verify_production_readonly.sql first).
-- Rollback: redeploy the previous code; keep the table (DROP TABLE public.customer_notes loses notes).
BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS public.customer_notes (
    id              BIGSERIAL   PRIMARY KEY,
    business_id     BIGINT      NOT NULL REFERENCES public.businesses(id) ON DELETE CASCADE,
    customer_id     BIGINT      NOT NULL REFERENCES public.customers(id)  ON DELETE CASCADE,
    body            TEXT        NOT NULL CHECK (char_length(body) BETWEEN 1 AND 2000),
    author_username TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS customer_notes_business_customer_idx
    ON public.customer_notes (business_id, customer_id, id DESC);

-- Backend (service role) only: RLS on with no policies, and no API-role privileges.
ALTER TABLE public.customer_notes ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.customer_notes FROM anon, authenticated;
REVOKE ALL ON SEQUENCE public.customer_notes_id_seq FROM anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.customer_notes TO service_role;
GRANT USAGE, SELECT ON SEQUENCE public.customer_notes_id_seq TO service_role;

NOTIFY pgrst, 'reload schema';
COMMIT;

-- Validate afterwards (read-only): expect rls = true and no anon/authenticated privileges.
-- SELECT relrowsecurity AS rls,
--        has_table_privilege('anon', oid, 'SELECT')          AS anon_read,
--        has_table_privilege('authenticated', oid, 'SELECT') AS auth_read
--   FROM pg_class WHERE oid = 'public.customer_notes'::regclass;
